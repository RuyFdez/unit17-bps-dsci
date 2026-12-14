"""Private on-demand inference. Batch, Streamlit and FastAPI share serving.predict."""

import hmac
import os
from datetime import datetime
from pathlib import Path
from typing import Annotated

import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field

import serving


class ForecastSlot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    date: str = Field(min_length=10, max_length=10)
    distrito: str = Field(min_length=1, max_length=80)
    shift: str = Field(min_length=1, max_length=50)


class ForecastRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    slots: list[ForecastSlot] = Field(min_length=1, max_length=63)


class ForecastAnswer(ForecastSlot):
    predicted_crashes: float
    standby_alert: bool


class ForecastResponse(BaseModel):
    mode: str
    forecasts: list[ForecastAnswer]


app = FastAPI(title="Madrid shift forecasts", version="1.0")
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def authorize(key: Annotated[str | None, Security(api_key_header)]) -> None:
    configured = os.environ.get("MADRID_API_KEY")
    if not configured:
        raise HTTPException(503, "La clave de acceso del servicio no está configurada.")
    if not key or not hmac.compare_digest(key.encode("utf-8"), configured.encode("utf-8")):
        raise HTTPException(401, "Clave de acceso ausente o incorrecta.", headers={"WWW-Authenticate": "APIKey"})


@app.post("/predict", response_model=ForecastResponse, dependencies=[Depends(authorize)])
def forecast(payload: ForecastRequest) -> ForecastResponse:
    mode = os.environ.get("MADRID_MODE", "replay")
    try:
        if mode == "replay":
            _, lookup = serving.replay()
        elif mode == "pilot":
            runtime = Path(os.environ.get("MADRID_RUNTIME", str(serving.HERE / "runtime")))
            lookup = serving.published_lookup(runtime, datetime.now(serving.MADRID).date())
        else:
            raise HTTPException(503, "Modo de despliegue no disponible.")
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(503, "La publicación del modelo no está disponible.") from exc

    rows = pd.DataFrame(slot.model_dump() for slot in payload.slots)
    try:
        answers = serving.predict(rows, lookup)
    except serving.ContractError as exc:
        raise HTTPException(422, str(exc)) from exc
    return ForecastResponse(mode=mode, forecasts=answers.to_dict("records"))
