"""Regression tests for incident escalation metadata and geofence schema validation."""

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models
from routers.geofence import GeofenceCreate
from services.incident_engine import incident_engine

ORG = 1
TABLES = [
    models.Organization.__table__,
    models.SystemSettings.__table__,
    models.Incident.__table__,
]

_engine = create_engine(
    "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
)
_Session = sessionmaker(autocommit=False, autoflush=False, bind=_engine)


@pytest.fixture
def db():
    models.Base.metadata.drop_all(bind=_engine, tables=TABLES)
    models.Base.metadata.create_all(bind=_engine, tables=TABLES)
    session = _Session()
    try:
        yield session
    finally:
        session.close()


def _det(attack_type: str, score: float, anomaly: float, severity: str, model_ver: str, cause: str):
    return {
        "drone_id": "ESC-1",
        "prediction": {
            "is_anomaly": True,
            "threat_score": score,
            "anomaly_score": anomaly,
            "severity": severity,
        },
        "explanation": {
            "ranked_features": [{"feature": "f", "shap_value": score, "magnitude": score}],
            "summary": {
                "Attack Type": attack_type,
                "Primary Cause": cause,
                "Secondary Cause": "None",
                "Supporting Indicators": "indicator-a",
            },
            "metadata": {
                "model_version": model_ver,
                "feature_engineering_version": f"{model_ver}-fe",
                "explanation_confidence_percent": 90.0,
            },
        },
    }


def test_escalation_respects_detector_severity_and_refreshes_relabel_fields(db):
    created = incident_engine.record_detection(
        db,
        _det("GEOFENCE_BREACH", 50.0, 50.0, "MEDIUM", "geofence-v1", "Inside zone"),
        organization_id=ORG,
    )
    assert created.created is True

    # Score 59.6 alone falls in MEDIUM band, but detector declares HIGH.
    escalated = incident_engine.record_detection(
        db,
        _det("GPS_SPOOFING", 59.6, 59.6, "HIGH", "physics-v1", "Implied speed exceeded limit"),
        organization_id=ORG,
    )
    assert escalated.escalated is True
    inc = escalated.incident
    assert inc is not None
    assert inc.severity == "HIGH"
    assert inc.attack_type == "GPS_SPOOFING"
    assert inc.anomaly_score == 59.6
    assert inc.model_version == "physics-v1"
    assert inc.feature_version == "physics-v1-fe"
    assert "GNSS" in (inc.recommended_action or "")
    assert inc.explanation_summary["primary_cause"] == "Implied speed exceeded limit"
    assert inc.explanation_summary["model_version"] == "physics-v1"
    assert inc.explanation_summary["severity_source"] == "detector"


def test_geofence_create_rejects_invalid_zone_type_and_severity():
    with pytest.raises(ValidationError):
        GeofenceCreate(name="bad-type", zone_type="TRIANGLE", coordinates=[[0, 0]])
    with pytest.raises(ValidationError):
        GeofenceCreate(
            name="bad-sev",
            zone_type="CIRCLE",
            coordinates={"center": [0, 0], "radius": 10},
            severity="SEVERE",
        )
    valid = GeofenceCreate(name="ok-zone", zone_type="CIRCLE", coordinates={"center": [0, 0], "radius": 100})
    assert valid.severity == "CRITICAL"
