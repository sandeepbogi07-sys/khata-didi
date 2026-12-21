from fastapi import FastAPI

app = FastAPI(
    title="Khata Didi",
    description=(
        "Turns Hindi voice notes from WhatsApp (or Telegram fallback) into "
        "confirmed ledger entries, a Business Passport PDF, scheme matches "
        "with sources, and a draft Mudra loan application."
    ),
    version="0.1.0",
)


@app.get("/health")
def health_check() -> dict[str, str]:
    """Basic service health check."""
    return {"status": "ok", "service": "khata-didi"}
