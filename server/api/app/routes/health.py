from fastapi import APIRouter

from loseme_core.version import build_info

router = APIRouter(tags=["health"])

@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/version")
def version():
    """Version, build commit and protocol of the server (VER-001); exempt
    from the API key like /health."""
    return build_info()

