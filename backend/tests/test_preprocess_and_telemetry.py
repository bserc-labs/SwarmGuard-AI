"""Regression tests for device-clock feature deltas in models_ml.preprocess."""

import math
from datetime import UTC, datetime, timedelta

import pandas as pd

from models_ml.preprocess import FeatureEngineer


def _frame(sample_times_ms):
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for i, st in enumerate(sample_times_ms):
        row = {
            "drone_id": "D1",
            "latitude": 34.0 + i * 0.0001,
            "longitude": -118.0,
            "altitude": 100.0 + i * 2.0,
            "speed": 10.0,
            "heading": 90.0,
            "battery": 95.0 - i,
            "flight_mode": "AUTO",
            "satellites": 12,
            # Deliberately skewed server arrival spacing (0.1 s instead of 1.0 s).
            "created_at": t0 + timedelta(milliseconds=i * 100),
        }
        if st is not None:
            row["sample_time_ms"] = st
        rows.append(row)
    return pd.DataFrame(rows)


def test_v2_features_prefer_sample_time_ms_over_arrival_time():
    df = _frame([0, 1000, 2000, 3000])
    out = FeatureEngineer(window_size=2).transform(df)
    assert math.isclose(out["time_delta"].iloc[-1], 1.0, rel_tol=1e-6)
    assert math.isclose(out["vertical_speed"].iloc[-1], 2.0, rel_tol=1e-6)


def test_v2_features_fall_back_to_created_at_when_sample_time_missing():
    df = _frame([None, None, None, None])
    out = FeatureEngineer(window_size=2).transform(df)
    assert math.isclose(out["time_delta"].iloc[-1], 0.1, rel_tol=1e-6)
    assert math.isclose(out["vertical_speed"].iloc[-1], 20.0, rel_tol=1e-6)
