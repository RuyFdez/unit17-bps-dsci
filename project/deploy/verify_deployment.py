"""Run from deploy/: python -m unittest -v verify_deployment."""

import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

import serving
from api import app as inference_app


class DeploymentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.day, cls.lookup = serving.replay()
        cls.expected = pd.read_csv(serving.DEMO / "notebook_predictions.csv", float_precision="round_trip")
        cls.keys = list(serving.REQUEST)

    def assert_predictions(self, observed, expected):
        keys = self.keys
        paired = observed.merge(expected, on=keys, suffixes=("_route", "_notebook"), validate="one_to_one")
        self.assertEqual(len(paired), len(observed))
        answer = serving.ANSWER
        deviation = float(np.max(np.abs(paired[f"{answer}_route"] - paired[f"{answer}_notebook"])))
        np.testing.assert_allclose(paired[f"{answer}_route"], paired[f"{answer}_notebook"], atol=1e-12, rtol=0)
        self.assertEqual(paired["standby_alert_route"].tolist(), paired["standby_alert_notebook"].tolist())
        print(f"\nParity: {len(paired)} predictions, max |route - notebook| = {deviation:.3g}, all alerts identical.")

    def test_batch_csv_and_full_day_equal_notebook(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            for suffix, sample, count in [("daily", [], 63), ("sample", ["--requests", "sample_requests.csv"], 15)]:
                output = path / f"{suffix}.csv"
                result = subprocess.run([sys.executable, "serving.py", "replay", *sample, "--output", str(output)],
                                        cwd=serving.HERE, text=True, capture_output=True, check=True)
                self.assertIn(f"{count} predicciones", result.stdout)
                answers = pd.read_csv(output, float_precision="round_trip")
                self.assertEqual(len(answers), count)
                self.assert_predictions(answers, self.expected)

    def test_streamlit_table_equal_notebook_and_filters(self):
        with patch.dict(os.environ, {"MADRID_MODE": "replay"}):
            app = AppTest.from_file(str(serving.HERE / "app.py"), default_timeout=20).run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.dataframe[0].value), 63)
            self.compare_app_table(app.dataframe[0].value, self.expected)
            app.selectbox[0].select("SALAMANCA").run()
            app.selectbox[1].select(serving.SHIFTS[1]).run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.dataframe[0].value), 1)
            self.compare_app_table(app.dataframe[0].value, self.expected)

    def test_api_matches_notebook_and_reports_authentication_and_validation(self):
        client = TestClient(inference_app)
        key = "unit-test-only"
        headers = {"X-API-Key": key}
        slots = self.expected[self.keys].to_dict("records")
        with patch.dict(os.environ, {"MADRID_MODE": "replay", "MADRID_API_KEY": key}):
            result = client.post("/predict", headers=headers, json={"slots": slots})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["mode"], "replay")
            self.assert_predictions(pd.DataFrame(result.json()["forecasts"]), self.expected)
            self.assertEqual(client.post("/predict", json={"slots": slots}).status_code, 401)
            self.assertEqual(client.post("/predict", headers={"X-API-Key": "wrong"}, json={"slots": slots}).status_code, 401)
            example = slots[0]
            invalid = [
                ([{**example, "distrito": "DISTRITO INVENTADO"}], "Distrito desconocido"),
                ([{**example, "shift": "24-30"}], "Turno desconocido"),
                ([{**example, "date": "26/09/2024"}], "AAAA-MM-DD"),
                ([{**example, "date": "2024-09-27"}], "fecha solicitada"),
                ([example, example], "duplicados"),
            ]
            for bad, message in invalid:
                result = client.post("/predict", headers=headers, json={"slots": bad})
                self.assertEqual(result.status_code, 422, result.text)
                self.assertIn(message, result.json()["detail"])
            self.assertEqual(client.post("/predict", headers=headers, json={"slots": slots + [example]}).status_code, 422)
        with patch.dict(os.environ, {"MADRID_API_KEY": ""}):
            self.assertEqual(client.post("/predict", headers=headers, json={"slots": slots}).status_code, 503)

    def compare_app_table(self, actual, expected):
        shifts = {"Mañana": serving.SHIFTS[0], "Tarde": serving.SHIFTS[1], "Noche histórica": serving.SHIFTS[2]}
        answers = actual.rename(columns={"Distrito": "distrito", "Accidentes previstos": serving.ANSWER,
                                         "Revisar refuerzo": "standby_alert"}).copy()
        answers["shift"] = answers["Turno"].str.split(" · ").str[0].map(shifts)
        answers["date"] = self.day.isoformat()
        self.assert_predictions(answers, expected)

    def test_five_invalid_requests_are_refused(self):
        valid = self.expected.iloc[[0]][self.keys].copy()
        cases = {
            "unknown_district": (valid.assign(distrito="DISTRITO INVENTADO"), "Distrito desconocido"),
            "unknown_shift": (valid.assign(shift="24-30"), "Turno desconocido"),
            "malformed_date": (valid.assign(date="26/09/2024"), "AAAA-MM-DD"),
            "unsupported_date": (valid.assign(date="2024-09-27"), "fecha solicitada"),
            "duplicate_request": (pd.concat([valid, valid]), "duplicados"),
        }
        for label, (bad, message) in cases.items():
            with self.subTest(label=label), self.assertRaisesRegex(serving.ContractError, message):
                serving.predict(bad, self.lookup)

    def test_missing_history_and_weather_are_refused(self):
        history = pd.read_csv(serving.DEMO / "history.csv")
        weather = pd.read_csv(serving.DEMO / "weather.csv")
        with self.assertRaisesRegex(serving.ContractError, "28 días anteriores"):
            serving.prepared_lookup(self.day, history.iloc[:-1], weather)
        with self.assertRaisesRegex(serving.ContractError, "tres turnos"):
            serving.prepared_lookup(self.day, history, weather.iloc[:-1])

    def test_0525_capture_0530_publication_and_idempotent_retry(self):
        day = self.day
        now = [datetime.combine(day, time(5, 25), tzinfo=serving.MADRID)]

        class FixedClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now[0].astimezone(tz)

        times = pd.date_range(datetime.combine(day, time()), periods=24, freq="h")
        hourly = {"time": times.strftime("%Y-%m-%dT%H:%M").tolist(), "precipitation": [0.0] * 24,
                  "temperature_2m": [17.0] * 24}
        with TemporaryDirectory() as folder, patch.object(serving, "datetime", FixedClock), patch.object(serving.requests, "get") as get:
            runtime = Path(folder)
            get.return_value.json.return_value = {"hourly": hourly}
            weather_path = serving.capture_weather(runtime)
            get.assert_called_once()
            history = (serving.DEMO / "history.csv").read_bytes()
            folder = runtime / "history"
            folder.mkdir()
            history_path = folder / f"{day}.csv"
            history_path.write_bytes(history)
            manifest = {"date": day.isoformat(), "closed_through": (day - timedelta(days=1)).isoformat(),
                        "available_at": now[0].isoformat(), "sha256": sha256(history).hexdigest()}
            (folder / f"{day}.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(serving.ContractError, "a partir de las 05:30"):
                serving.publish(runtime, day)

            now[0] = datetime.combine(day, serving.CUTOFF, tzinfo=serving.MADRID)
            weather = serving.read_json(weather_path)
            weather_path.write_text(json.dumps({**weather, "captured_at": (now[0] + timedelta(seconds=1)).isoformat()}))
            with self.assertRaisesRegex(serving.ContractError, "preceder al corte"):
                serving.publish(runtime, day)
            weather_path.write_text(json.dumps(weather))
            path, answers = serving.publish(runtime, day)
            self.assertEqual(len(answers), 63)
            view = serving.predict(serving.daily_requests(day), serving.published_lookup(runtime, day))
            self.assert_predictions(view, answers)
            previous = path.read_bytes()
            history_path.unlink()
            retried_path, retried = serving.publish(runtime, day)
            self.assertEqual(retried_path.read_bytes(), previous)
            self.assert_predictions(retried, answers)


if __name__ == "__main__":
    unittest.main()
