from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from app.database import get_db
from app.models.ui_parameter import ActivityConfig
from app.ml.model_loader import get_ml_manager

router = APIRouter()

# Validated high-precision activity classes (ML v3.0.0)
# Excluded: ETC (non-activity), MOV/LCK/ATT/DEF/URI (insufficient data / poor CV),
# and DRN/FES/GRZ/SLT/BMN/ESC (incompatible g-unit sensor orientation).
DEFAULT_ACTIVITIES_MAP = {
    "RUS": {"code": "RUS", "name": "Ruminating", "color": "#06b6d4", "icon": "fa-arrows-spin", "category": "Digestion"},
    "FEP": {"code": "FEP", "name": "Feeding", "color": "#10b981", "icon": "fa-bowl-food", "category": "Nutrition"},
    "REL": {"code": "REL", "name": "Lying Rest", "color": "#8b5cf6", "icon": "fa-bed", "category": "Rest"},
    "RES": {"code": "RES", "name": "Standing Rest", "color": "#64748b", "icon": "fa-pause", "category": "Rest"},
}

_ACTIVITIES_CACHE = dict(DEFAULT_ACTIVITIES_MAP)


@router.get("/activities")
def get_activities(db: Session = Depends(get_db)):
    global _ACTIVITIES_CACHE
    try:
        from app.database import SessionLocal
        session = db if isinstance(db, Session) else SessionLocal()
        try:
            configs = session.query(ActivityConfig).all()
            if configs:
                activity_map = {}
                for cfg in configs:
                    if cfg.code in DEFAULT_ACTIVITIES_MAP:
                        activity_map[cfg.code] = {
                            "code": cfg.code,
                            "name": cfg.name,
                            "color": cfg.color,
                            "icon": cfg.icon,
                            "category": cfg.category,
                        }
                if activity_map:
                    _ACTIVITIES_CACHE = activity_map
                    return {"success": True, "activities": activity_map}
        finally:
            if session is not db:
                session.close()
    except Exception:
        pass

    return {"success": True, "activities": DEFAULT_ACTIVITIES_MAP}


@router.get("/model-info")
def get_model_info():
    """Return metadata, CV metrics, retained/removed classes, and estrus gating config."""
    mgr = get_ml_manager()
    meta = mgr.metadata or {}
    return {
        "success": True,
        "model_version": meta.get("model_version", "3.0.0"),
        "feature_count": meta.get("feature_count", 52),
        "window_size": meta.get("window_size", 80),
        "sampling_rate_hz": meta.get("sampling_rate_hz", 10.0),
        "activity_classes": meta.get("activity_classes", list(DEFAULT_ACTIVITIES_MAP.keys())),
        "merged_classes": meta.get("merged_classes", {"FED": "FEP"}),
        "removed_classes": meta.get("removed_classes", {}),
        "best_activity_model": meta.get("best_activity_model", "ExtraTreesClassifier"),
        "activity_cv_metrics": meta.get("activity_cv_metrics", {}),
        "best_heat_model": meta.get("best_heat_model", "Physiologically-Gated Restlessness Scorer"),
        "estrus_config": meta.get("estrus_config", {}),
    }
