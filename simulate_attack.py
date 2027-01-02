"""Swarm attack simulator -- drives the live demo against a running backend.

Usage:
    export SWARMGUARD_USER=admin
    export SWARMGUARD_PASSWORD=...
    python simulate_attack.py --delay 2 --attack GPS_SPOOFING --once

The device key is taken from DRONE_API_KEY if that is set, and otherwise from
./secrets/drone_api_key -- the same file docker-compose.yml mounts into the
backend -- so under compose there is nothing to copy and nothing to mismatch.
"""

import argparse
import math
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

# Base coordinates around a defense sector (synthetic demo coordinates)
BASE_LAT = 34.0522
BASE_LNG = -118.2437

# Metres per degree of latitude; keeps reported speed consistent with GPS motion.
DEG_LAT_METERS = 111_320.0


def _device_key() -> str | None:
    """DRONE_API_KEY, else the secret file compose mounts into the backend."""
    value = os.environ.get("DRONE_API_KEY")
    if value:
        return value
    secrets_dir = os.environ.get("SWARMGUARD_SECRETS_DIR") or Path(__file__).resolve().parent / "secrets"
    try:
        return (Path(secrets_dir) / "drone_api_key").read_text().strip() or None
    except OSError:
        return None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Drive synthetic SwarmGuard telemetry and attacks.")
    parser.add_argument(
        "--url",
        default=os.environ.get("SWARMGUARD_API", "http://localhost:8000"),
        help="Base API URL (e.g. http://localhost:8000 or https://localhost/api).",
    )
    parser.add_argument("--drones", type=int, default=12, help="Number of simulated drones (default: 12).")
    parser.add_argument("--interval", type=float, default=1.5, help="Packet interval in seconds (default: 1.5).")
    parser.add_argument("--delay", type=float, default=5.0, help="Initial nominal warmup in seconds (default: 5).")
    parser.add_argument(
        "--attack-every",
        type=float,
        default=20.0,
        help="Seconds between attack waves (default: 20).",
    )
    parser.add_argument("--duration", type=float, default=10.0, help="Attack duration in seconds (default: 10).")
    parser.add_argument(
        "--attack",
        choices=["random", "GPS_SPOOFING", "SIGNAL_JAMMING"],
        default="random",
        help="Attack type to inject (default: random).",
    )
    parser.add_argument("--once", action="store_true", help="Run a single attack cycle and exit cleanly.")
    parser.add_argument("--insecure", action="store_true", help="Disable TLS certificate verification (dev only).")
    parser.add_argument("--ca", help="Path to a CA certificate bundle for TLS verification.")
    parser.add_argument("--cert", help="Optional mTLS client certificate path.")
    parser.add_argument("--key", help="Optional mTLS client private key path.")
    return parser.parse_args(argv)


def _tls_options(args: argparse.Namespace) -> tuple[bool | str, tuple[str, str] | None]:
    verify: bool | str = False if args.insecure else (args.ca if args.ca else True)
    cert: tuple[str, str] | None = None
    if args.cert or args.key:
        if not (args.cert and args.key):
            sys.exit("Pass both --cert and --key together for mTLS.")
        cert = (args.cert, args.key)
    return verify, cert


def authenticate(
    base_url: str,
    username: str,
    password: str | None,
    api_key: str | None,
    verify: bool | str,
) -> dict[str, str]:
    """Exchange operator credentials for a bearer token."""
    if not password:
        sys.exit("SWARMGUARD_PASSWORD is not set. Export the operator password first.")
    if not api_key:
        sys.exit(
            "No device key: set DRONE_API_KEY, or run scripts/init-secrets.sh so that "
            "./secrets/drone_api_key exists. It must be the value the backend runs with."
        )

    login_url = f"{base_url.rstrip('/')}/auth/login"
    try:
        resp = requests.post(
            login_url,
            data={"username": username, "password": password},
            timeout=10,
            verify=verify,
        )
    except requests.RequestException as exc:
        sys.exit(f"Could not reach {login_url}: {exc}")

    if resp.status_code != 200:
        sys.exit(f"Login failed for '{username}' [HTTP {resp.status_code}]: {resp.text}")

    token = resp.json().get("access_token")
    if not token:
        sys.exit(f"Login succeeded but returned no access_token: {resp.text}")

    print(f"Authenticated as '{username}'")
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "x-drone-api-key": api_key,
    }


class DroneSimulator:
    def __init__(self, drone_id: str, offset_x: float, offset_y: float, interval: float):
        self.drone_id = drone_id
        self.lat = BASE_LAT + offset_x
        self.lng = BASE_LNG + offset_y
        self.nominal_altitude = random.uniform(120.0, 220.0)
        self.altitude = self.nominal_altitude
        self.speed = random.uniform(12.0, 25.0)
        self.battery = 100.0
        self.heading = random.uniform(0.0, 360.0)
        self.satellites = random.randint(10, 15)
        self.sequence = 0
        self.interval = interval
        self.under_attack = False
        self.attack_type: str | None = None
        # Simulated autopilot boot clock: monotonic, like MAVLink time_boot_ms.
        self.boot_monotonic = time.monotonic()

    def update_position(self) -> None:
        self.sequence += 1
        self.battery = max(10.0, self.battery - random.uniform(0.01, 0.05))

        if self.under_attack:
            if self.attack_type == "GPS_SPOOFING":
                self.lat += random.uniform(-0.05, 0.05)
                self.lng += random.uniform(-0.05, 0.05)
                self.speed = 15.0
                self.satellites = random.randint(1, 3)
            elif self.attack_type == "SIGNAL_JAMMING":
                self.altitude = 0.0
                self.satellites = 0
                self.speed = 0.0
        else:
            angle = (self.sequence * 0.05) % (2 * math.pi)
            step_deg = 0.0002
            self.lat += step_deg * math.cos(angle)
            self.lng += step_deg * math.sin(angle)

            true_ground_speed = (step_deg * DEG_LAT_METERS) / self.interval
            self.speed = max(0.0, true_ground_speed + random.uniform(-1.0, 1.0))
            if self.altitude < self.nominal_altitude - 5.0:
                self.altitude = min(self.nominal_altitude, self.altitude + 15.0)
            else:
                self.altitude = _clamp(self.altitude + random.uniform(-3.0, 3.0), 120.0, 220.0)
            self.heading = (self.heading + random.uniform(-5, 5)) % 360
            self.satellites = random.randint(10, 15)

    def send_telemetry(
        self,
        ingest_url: str,
        headers: dict[str, str],
        verify: bool | str,
        cert: tuple[str, str] | None,
    ) -> None:
        self.update_position()
        packet = {
            "drone_id": self.drone_id,
            "latitude": round(self.lat, 6),
            "longitude": round(self.lng, 6),
            "altitude": round(self.altitude, 2),
            "speed": round(self.speed, 2),
            "heading": round(self.heading, 2),
            "battery": round(self.battery, 1),
            "flight_mode": "AUTO",
            "armed_status": True,
            "satellites": self.satellites,
            "packet_sequence": self.sequence,
            "sample_time_ms": int((time.monotonic() - self.boot_monotonic) * 1000),
        }

        try:
            resp = requests.post(
                ingest_url,
                json=packet,
                headers=headers,
                timeout=3,
                verify=verify,
                cert=cert,
            )
            if resp.status_code == 200:
                state = "[ATTACK]" if self.under_attack else "[NOMINAL]"
                print(
                    f"{state} {self.drone_id} -> "
                    f"Lat: {packet['latitude']}, Lng: {packet['longitude']}, "
                    f"Alt: {packet['altitude']}m, Speed: {packet['speed']}m/s, "
                    f"Sats: {packet['satellites']}"
                )
            elif resp.status_code == 401:
                print(f"[401] {self.drone_id} -> token rejected or expired.")
            elif resp.status_code == 403:
                print(f"[403] {self.drone_id} -> DRONE_API_KEY or mTLS cert rejected.")
            else:
                print(f"[HTTP {resp.status_code}] {self.drone_id} -> {resp.text}")
        except requests.RequestException as exc:
            print(f"[CONNECT ERROR] {self.drone_id} -> {exc}")


def run_drone_loop(
    drone: DroneSimulator,
    ingest_url: str,
    headers: dict[str, str],
    verify: bool | str,
    cert: tuple[str, str] | None,
    stop_event: threading.Event,
) -> None:
    while not stop_event.is_set():
        drone.send_telemetry(ingest_url, headers, verify, cert)
        stop_event.wait(drone.interval)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.drones < 1:
        sys.exit("--drones must be at least 1.")
    if args.interval <= 0:
        sys.exit("--interval must be greater than 0.")

    verify, cert = _tls_options(args)
    username = os.environ.get("SWARMGUARD_USER", "admin")
    password = os.environ.get("SWARMGUARD_PASSWORD")
    api_key = _device_key()

    print("==========================================================")
    print("SWARMGUARD-AI: MULTI-DRONE SWARM ATTACK SIMULATION")
    print("==========================================================")

    headers = authenticate(args.url, username, password, api_key, verify)
    ingest_url = f"{args.url.rstrip('/')}/telemetry/ingest"

    print(f"Configuring {args.drones} autonomous swarm drones -> {ingest_url}")
    drones = [
        DroneSimulator(
            f"DRONE-ALPHA-{i:02d}",
            random.uniform(-0.02, 0.02),
            random.uniform(-0.02, 0.02),
            args.interval,
        )
        for i in range(1, args.drones + 1)
    ]

    stop_event = threading.Event()
    executor = ThreadPoolExecutor(max_workers=max(1, args.drones + 2))
    try:
        for drone in drones:
            executor.submit(run_drone_loop, drone, ingest_url, headers, verify, cert, stop_event)

        if stop_event.wait(args.delay):
            return

        print(f"\nAttack controller active (mode={args.attack}, every {args.attack_every}s).\n")
        while not stop_event.is_set():
            victim = random.choice(drones)
            attack = (
                random.choice(["GPS_SPOOFING", "SIGNAL_JAMMING"])
                if args.attack == "random"
                else args.attack
            )
            print(f"\n[ATTACK LAUNCHED] Injecting {attack} into {victim.drone_id}\n")
            victim.under_attack = True
            victim.attack_type = attack

            if stop_event.wait(args.duration):
                break
            print(f"\n[RECOVERED] {victim.drone_id} returning to nominal patrol.\n")
            victim.under_attack = False
            victim.attack_type = None

            if args.once:
                break
            if stop_event.wait(args.attack_every):
                break
    except KeyboardInterrupt:
        print("\nStopping simulator...")
    finally:
        stop_event.set()
        executor.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    main()
