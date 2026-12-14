"""Madrid inference contract. The 05:30 batch and Streamlit both call predict()."""

import argparse
import json
import logging
import sys
import warnings
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import joblib
import numpy as np
import pandas as pd
import requests
import sklearn

HERE = Path(__file__).resolve().parent
MODEL = HERE.parent / "model.joblib"
CARD_PATH = HERE / "model_card.json"
DEMO = HERE / "demo"
MADRID = ZoneInfo("Europe/Madrid")
CUTOFF = time(5, 30)
HOURS_CAPTURE_START = time(5, 0)
TASK = "regression"
REQUEST = ("date", "distrito", "shift")
SHIFTS = ("Morning (06-14)", "Afternoon (14-22)", "Night (22-06)")
HISTORY = (*REQUEST, "crash_count", "vulnerable_crashes")
WEATHER = ("shift", "precip_mm", "temp_mean_c")
ANSWER = "predicted_crashes"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"


class ContractError(ValueError):
    """The requested prediction cannot be issued with the supplied inputs."""


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def parse_date(value):
    try:
        result = date.fromisoformat(value)
        if result.isoformat() != value:
            raise ValueError
    except (TypeError, ValueError):
        raise ContractError("La fecha debe tener formato AAAA-MM-DD.") from None
    return result


def timestamp(value, label):
    try:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError):
        raise ContractError(f"{label} requiere una fecha, hora y zona ISO 8601.") from None
    return instant.astimezone(MADRID)


def atomic_text(path, contents):
    path.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(contents)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


@lru_cache(maxsize=1)
def load_model():
    card = read_json(CARD_PATH)
    version = card["versions"]["scikit-learn"]
    if sklearn.__version__ != version:
        warnings.warn(f"Ridge guardado con scikit-learn {version}; versión local {sklearn.__version__}.", stacklevel=2)
    # Trusted artifact from Part A in the local package. Never load a model supplied via the app.
    estimator = joblib.load(MODEL)
    if tuple(estimator.feature_names_in_) != tuple(card["inputs"]):
        raise ContractError("El modelo y su ficha tienen columnas distintas.")
    categories = estimator.named_steps["prep"].named_transformers_["cat"].categories_
    districts = tuple(sorted(categories[0]))
    if len(districts) != 21 or set(categories[1]) != set(SHIFTS):
        raise ContractError("El modelo no tiene los 21 distritos y los tres turnos esperados.")
    return estimator, card, districts


def daily_requests(day):
    return pd.DataFrame([(day.isoformat(), district, shift) for district in load_model()[2]
                         for shift in SHIFTS], columns=REQUEST)


def require_columns(frame, columns, label):
    if set(frame.columns) != set(columns) or not frame.columns.is_unique:
        raise ContractError(f"Columnas inválidas en {label}. Se esperan {', '.join(columns)}.")


def prepared_lookup(day, history, weather):
    """Recreate the notebook's lags, rolling statistics, weather and calendar columns."""
    require_columns(history, HISTORY, "historial")
    require_columns(weather, WEATHER, "meteorología")
    request_grid = daily_requests(day)
    districts = load_model()[2]
    prior_days = [(day - timedelta(days=offset)).isoformat() for offset in range(28, 0, -1)]
    expected = pd.MultiIndex.from_product([prior_days, districts, SHIFTS], names=REQUEST)
    recorded = history.set_index(list(REQUEST))
    if not recorded.index.is_unique or len(recorded) != len(expected) or not expected.isin(recorded.index).all():
        raise ContractError("El historial debe contener los 28 días anteriores completos y una fila por distrito y turno.")
    counts = recorded.loc[expected, ["crash_count", "vulnerable_crashes"]].apply(pd.to_numeric, errors="coerce")
    if (not np.isfinite(counts.to_numpy()).all() or counts.lt(0).any().any()
            or counts.mod(1).ne(0).any().any() or counts["vulnerable_crashes"].gt(counts["crash_count"]).any()):
        raise ContractError("Los recuentos deben ser enteros no negativos y los vulnerables no pueden superar el total.")
    weather = weather.set_index("shift")
    if not weather.index.is_unique or set(weather.index) != set(SHIFTS):
        raise ContractError("La meteorología debe cubrir exactamente los tres turnos.")
    weather = weather.apply(pd.to_numeric, errors="coerce")
    if not np.isfinite(weather.to_numpy()).all() or weather["precip_mm"].lt(0).any():
        raise ContractError("Temperatura y precipitación deben ser finitas y la precipitación no puede ser negativa.")

    rows = request_grid.merge(weather, on="shift", validate="many_to_one")
    weekday = day.weekday()
    rows["is_weekend"] = int(weekday in (5, 6))
    rows["is_weekend_night"] = (rows["shift"].eq(SHIFTS[2]) & (weekday in (4, 5, 6))).astype(int)
    rows["dow_sin"] = np.sin(2 * np.pi * weekday / 7.0)
    rows["dow_cos"] = np.cos(2 * np.pi * weekday / 7.0)
    rows["month_sin"] = np.sin(2 * np.pi * (day.month - 1) / 12.0)
    rows["month_cos"] = np.cos(2 * np.pi * (day.month - 1) / 12.0)
    rows["is_rainy_shift"] = rows["precip_mm"].gt(2.0).astype(int)

    grouped = counts.groupby(level=["distrito", "shift"], sort=False)
    ranges = grouped.agg(roll_28d_mean=("crash_count", "mean"), roll_28d_std=("crash_count", "std"),
                         roll_28d_vuln_mean=("vulnerable_crashes", "mean"))
    ranges["roll_7d_mean"] = grouped["crash_count"].apply(lambda series: series.iloc[-7:].mean())
    for lag in (1, 7, 14):
        ranges[f"lag_{lag}d_same_shift"] = grouped["crash_count"].nth(-lag).droplevel("date")
    rows = rows.merge(ranges, on=["distrito", "shift"], validate="one_to_one")
    rows["rain_x_roll28"] = rows["precip_mm"] * rows["roll_28d_mean"]
    return rows


def prepare(requests_frame, lookup):
    require_columns(requests_frame, REQUEST, "solicitud")
    if requests_frame.empty or requests_frame.duplicated(list(REQUEST)).any():
        raise ContractError("La solicitud debe contener al menos una fila y carecer de duplicados.")
    for value in requests_frame["date"].unique():
        parse_date(value)
    _, card, districts = load_model()
    if not requests_frame["distrito"].isin(districts).all():
        raise ContractError("Distrito desconocido.")
    if not requests_frame["shift"].isin(SHIFTS).all():
        raise ContractError("Turno desconocido.")
    rows = requests_frame[list(REQUEST)].merge(lookup, on=list(REQUEST), how="left", validate="one_to_one", indicator=True)
    if rows["_merge"].ne("both").any():
        raise ContractError("La fecha solicitada no existe en la publicación disponible.")
    features = rows[card["inputs"]]
    numeric = features.drop(columns=["distrito", "shift"])
    if not np.isfinite(numeric.to_numpy(dtype=float)).all():
        raise ContractError("Faltan valores válidos en las variables del modelo.")
    return features


def predict(requests_frame, lookup):
    """One prediction path for the file batch, the daily batch and Streamlit."""
    estimator, card, _ = load_model()
    features = prepare(requests_frame, lookup)
    values = np.maximum(0.0, estimator.predict(features))
    answers = requests_frame[list(REQUEST)].reset_index(drop=True).copy()
    answers[ANSWER] = values
    answers["standby_alert"] = values >= card["standby_alert"]["threshold"]
    return answers


def replay():
    manifest = read_json(DEMO / "manifest.json")
    day = parse_date(manifest["date"])
    return day, prepared_lookup(day, pd.read_csv(DEMO / "history.csv"), pd.read_csv(DEMO / "weather.csv"))


def weather_aggregate(hourly, day):
    hours = pd.DataFrame(hourly)[["time", "precipitation", "temperature_2m"]]
    hours["time"] = pd.to_datetime(hours["time"], errors="coerce")
    expected = pd.date_range(datetime.combine(day, time()), periods=24, freq="h")
    if len(hours) != 24 or not pd.DatetimeIndex(hours["time"]).equals(expected):
        raise ContractError("La API no devolvió las 24 horas locales del día con la convención del notebook.")
    minutes = hours["time"].dt.hour
    hours["shift"] = np.select([minutes.between(6, 13), minutes.between(14, 21)], SHIFTS[:2], default=SHIFTS[2])
    numbers = hours[["precipitation", "temperature_2m"]].apply(pd.to_numeric, errors="coerce")
    if not np.isfinite(numbers.to_numpy()).all() or numbers["precipitation"].lt(0).any():
        raise ContractError("La API devolvió valores meteorológicos incompletos o inválidos.")
    hours[numbers.columns] = numbers
    return hours.groupby("shift", as_index=False).agg(precip_mm=("precipitation", "sum"), temp_mean_c=("temperature_2m", "mean"))


def capture_weather(runtime):
    started = datetime.now(MADRID)
    day = started.date()
    cutoff = datetime.combine(day, CUTOFF, tzinfo=MADRID)
    if not HOURS_CAPTURE_START <= started.time() < CUTOFF:
        raise ContractError("La captura operativa debe comenzar entre las 05:00 y las 05:30 de Madrid.")
    response = requests.get(FORECAST_URL, params={"latitude": 40.4168, "longitude": -3.7038,
                            "timezone": "Europe/Madrid", "start_date": day.isoformat(), "end_date": day.isoformat(),
                            "hourly": "precipitation,temperature_2m"}, timeout=30)
    response.raise_for_status()
    weather = weather_aggregate(response.json()["hourly"], day)
    captured = datetime.now(MADRID)
    if captured > cutoff:
        raise ContractError("La respuesta meteorológica llegó después de las 05:30.")
    path = runtime / "weather" / f"{day}.json"
    atomic_text(path, json.dumps({"date": day.isoformat(), "source": FORECAST_URL,
                                 "captured_at": captured.isoformat(), "weather": weather.to_dict("records")}) + "\n")
    return path


def live_inputs(runtime, day):
    cutoff = datetime.combine(day, CUTOFF, tzinfo=MADRID)
    if datetime.now(MADRID) < cutoff:
        raise ContractError("El batch de hoy se publica a partir de las 05:30 de Madrid.")
    manifest = read_json(runtime / "history" / f"{day}.json")
    weather = read_json(runtime / "weather" / f"{day}.json")
    history_path = runtime / "history" / f"{day}.csv"
    history_bytes = history_path.read_bytes()
    closed_through = day - timedelta(days=1)
    available = timestamp(manifest.get("available_at"), "available_at")
    captured = timestamp(weather.get("captured_at"), "captured_at")
    if (manifest.get("date") != day.isoformat() or manifest.get("closed_through") != closed_through.isoformat()
            or not datetime.combine(day, time(), tzinfo=MADRID) <= available <= cutoff
            or manifest.get("sha256") != sha256(history_bytes).hexdigest()):
        raise ContractError("El historial cerrado debe estar disponible antes del corte y coincidir con su manifiesto.")
    if (weather.get("date") != day.isoformat() or weather.get("source") != FORECAST_URL
            or not datetime.combine(day, HOURS_CAPTURE_START, tzinfo=MADRID) <= captured <= cutoff):
        raise ContractError("La captura de Open-Meteo debe corresponder al día y preceder al corte.")
    lookup = prepared_lookup(day, pd.read_csv(BytesIO(history_bytes)), pd.DataFrame(weather["weather"]))
    return lookup, {"history_available_at": available.isoformat(), "weather_captured_at": captured.isoformat()}


def publish(runtime, day):
    path = runtime / "published" / f"{day}.json"
    if path.exists():
        return path, pd.DataFrame(read_publication(path, day)["answers"])
    lookup, provenance = live_inputs(runtime, day)
    answers = predict(daily_requests(day), lookup)
    bundle = {"date": day.isoformat(), "mode": "pilot", "model_sha256": sha256(MODEL.read_bytes()).hexdigest(),
              "published_at": datetime.now(MADRID).isoformat(), **provenance,
              "lookup": lookup.to_dict("records"), "answers": answers.to_dict("records")}
    atomic_text(path, json.dumps(bundle, allow_nan=False) + "\n")
    return path, answers


def read_publication(path, day):
    bundle = read_json(path)
    if bundle.get("date") != day.isoformat() or bundle.get("mode") != "pilot":
        raise ContractError("La publicación no corresponde a la fecha solicitada.")
    if bundle.get("model_sha256") != sha256(MODEL.read_bytes()).hexdigest():
        raise ContractError("La publicación corresponde a otro artefacto de modelo.")
    return bundle


def published_lookup(runtime, day):
    return pd.DataFrame(read_publication(runtime / "published" / f"{day}.json", day)["lookup"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=HERE / "runtime")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("capture-weather", help="Captura Open-Meteo antes de las 05:30")
    commands.add_parser("daily", help="Publica las 63 predicciones de hoy a partir de las 05:30")
    demo = commands.add_parser("replay", help="Ejecuta la demostración reproducible del 26/09/2024")
    demo.add_argument("--requests", type=Path, help="CSV de solicitudes de la fecha de demostración")
    demo.add_argument("--output", type=Path, default=Path("answers-replay.csv"))
    args = parser.parse_args(argv)
    try:
        if args.command == "capture-weather":
            print(f"Captura guardada en {capture_weather(args.runtime)}")
        elif args.command == "daily":
            day = datetime.now(MADRID).date()
            path, answers = publish(args.runtime, day)
            output = path.with_suffix(".csv")
            atomic_text(output, answers.to_csv(index=False))
            print(f"{day}: {len(answers)} predicciones en {output}")
        else:
            day, lookup = replay()
            requests_frame = pd.read_csv(args.requests, dtype=str) if args.requests else daily_requests(day)
            answers = predict(requests_frame, lookup)
            atomic_text(args.output, answers.to_csv(index=False))
            print(f"{day}: {len(answers)} predicciones de demostración en {args.output}")
    except (ContractError, OSError, ValueError, KeyError, TypeError, requests.RequestException) as exc:
        logging.error("Publicación rechazada: %s", exc)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
