# Deployment of the Madrid district-shift crash forecast

## 0. Summary

The Shift Operations Commander can review 63 Ridge forecasts at the 05:30 Madrid briefing, then filter them in Streamlit. An authenticated FastAPI route serves an internal planning client. The batch, app and API were verified using a historical day, with a simulated cutoff for the daily batch. The official Google Cloud estimate is USD 0.12/month for the selected Cloud Run components. A gross list-rate sensitivity is USD 1.83/month including paid Scheduler, compared with USD 7/month for the AWS single-instance option. Live operation needs closed incident counts and a review of the overnight definition.

## 1. Who uses it, when, and through which route

The Police and SAMUR shift commander has a scheduled allocation decision. A pre-briefing task captures Open-Meteo at 05:25. The 05:30 batch writes 63 district-shift predictions and an audit CSV. Streamlit supports the briefing and ad hoc drill-down. An authenticated `POST /predict` accepts one to 63 selections for a planning-system integration. These are complementary routes. Alerts flag flexible reserve decisions for human review.

## 2. The serving contract

The user supplies `date`, `distrito` and `shift`. In the replay, `2024-09-26,SALAMANCA,Afternoon (14-22)` returns **1.94 expected crashes** and `standby_alert=true`. CSV retains precision. All three routes use the Part A zero floor and the card’s 1.0 scenario threshold, based on explicit assumed costs.

| Source | Inputs and timing |
|---|---|
| Request | `distrito`, `shift` and an ISO calendar date, all known during the briefing |
| Computed from the request | `is_weekend`, `is_weekend_night`, `dow_sin`, `dow_cos`, `month_sin`, `month_cos`, using the notebook’s local calendar convention |
| Weather capture | `precip_mm` and `temp_mean_c` from one Madrid forecast captured before 05:30; `is_rainy_shift` uses `precip_mm > 2` |
| Closed history | Same-shift 1-, 7- and 14-day lags; 7- and 28-day means; 28-day sample standard deviation; 28-day vulnerable-crash mean. Every input date precedes the target date. |
| Both sources | `rain_x_roll28` multiplies shift precipitation by the prior 28-day crash mean. |

The pilot expects an aggregate CSV `runtime/history/YYYY-MM-DD.csv`, where the filename is the **forecast day**. It contains exactly 1,764 rows for the prior 28 calendar days × districts × shifts, including genuine zero-count rows. Its columns are `date,distrito,shift,crash_count,vulnerable_crashes`. Place the completed CSV first and publish its sibling `YYYY-MM-DD.json` second. The JSON keys are `date`, `closed_through` (the previous local date), `available_at` (ISO timestamp with offset, between midnight and the cutoff), and `sha256` (the CSV byte digest). `capture-weather` produces `runtime/weather/YYYY-MM-DD.json`. The model uses `06–14`, `14–22` and the notebook’s night bucket `00–06 plus 22–24` on one calendar date. A continuous operational night requires a new aligned training and evaluation run.

## 3. Files and how to run them

`serving.py` holds the contract, `predict()`, weather capture and batch. Both `app.py` and `api.py` call `predict()`. The model card records versions, feature order and the alert rule. The pipeline stays at `../model.joblib`. `demo/` holds the historical fixture, `verify_deployment.py` exercises all three routes, and `register-schedule.ps1` defines the Windows tasks.

From `project/deploy/`, with Python 3.12:

```powershell
python -m pip install -r requirements.txt
python serving.py replay --output answers-replay.csv
python serving.py replay --requests sample_requests.csv --output answers-sample.csv
python -m unittest -v verify_deployment
python -m streamlit run app.py --server.address 127.0.0.1 --browser.gatherUsageStats false
```

Start the private API from a second shell in the same folder. Set a temporary key for this local run. A service deployment should inject a rotated key from its secret store.

```powershell
$env:MADRID_API_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
python -m uvicorn api:app --host 127.0.0.1 --port 8000
```

Use the configured key in the `X-API-Key` header and a JSON body such as `{"slots":[{"date":"2024-09-26","distrito":"SALAMANCA","shift":"Afternoon (14-22)"}]}`. Serve both UIs through private ingress in a pilot. Set `MADRID_MODE=pilot` and the same `MADRID_RUNTIME` for API and app to use the dated daily publication.

To configure the Windows pilot on a host set to Madrid time, preview with `.\register-schedule.ps1 -Python (Get-Command python).Source -Preview`. Run the same command without `-Preview` to register the two tasks. They run under the logged-in user. The underlying commands are `python serving.py capture-weather` and `python serving.py daily`. For the app, set `$env:MADRID_MODE = 'pilot'` before launching Streamlit. The default runtime directory is beside `serving.py`. When using another location, give the scheduler `-Runtime` and set `MADRID_RUNTIME` in the Streamlit process to match. The local delivery uses replay mode. Pilot scheduling requires an actual aggregate incident feed and a host that is running at the scheduled times.

## 4. Proof that it works

The fixture reproduces the Part A MAE of **0.750** across 9,072 district-shifts. Batch, Streamlit and FastAPI match all 63 notebook forecasts on 26 September 2024 within `6.66e-16` crashes and match every alert. Tests also cover a 15-row batch, Salamanca’s afternoon, the simulated 05:30 cutoff and an idempotent retry. The acceptance tolerance is `1e-12`. Stale or incomplete inputs are refused.

| Invalid request | Response |
|---|---|
| Invented district | Distrito desconocido |
| Invalid shift | Turno desconocido |
| Day in `DD/MM/YYYY` format | ISO date required |
| Well-formed date outside the loaded publication | Date not available |
| Duplicate district-shift request | Duplicate requests refused |

FastAPI returned HTTP 422 for the five rows above and 401 for a missing or incorrect key. The Streamlit test reads the rendered table and applies both filters. [Streamlit screenshot](app.jpg) · [Verification log](evidence/verification.txt) · [Expected notebook forecasts](demo/notebook_predictions.csv)

## 5. Security and data protection

| Risk | Implemented control and pilot control |
|---|---|
| Stale or incomplete inputs | Cutoff checks, all 28 prior days, complete 21-district × 3-shift grid, and no fabricated zero rows |
| Changed feed or model | File digest checks, input order verified against the model card, an atomic publication with its model digest, and a trusted local model package |
| Unauthorised access | Bind app and API to loopback. The API checks an environment-injected key and refuses operation when the secret is unset. A cloud pilot requires private ingress, organisational sign-on and a least-privilege job identity. |
| Unnecessary disclosure | The service ingests district-shift counts and weather. It avoids names, precise locations and incident-level records. Record job status, run time, date, row count and version. Limit logs and runtime files to authorised staff. |

For pilot governance, keep the approved aggregate files and backups in a chosen EU region, and have the organisation set access and retention before using any internal data. The GDPR data-minimisation principle applies to any upstream processing of personal data. The demo package contains aggregates. It excludes the original police rows and production credentials.

## 6. Cloud and cost

The [official Google Cloud estimate](https://cloud.google.com/products/calculator/estimate-preview/CiQ5YjA1MzJkZS1hYjQ5LTQ1ZjEtOGRlMS00MTQ0YWExZTU4OTYQAQ%3D%3D) on 14 December 2026 showed **USD 0.12/month** for Cloud Run in Belgium, with 1 vCPU and 512 MiB. It prices 100 one-minute job runs (60 planned, plus retry headroom) and a request-based service profile of 1,000 one-minute active requests, one concurrent request and zero minimum instances. That is a compute scenario for the app and API. [Calculator capture](evidence/google-cloud-estimate.jpg)

A separate gross sensitivity at published rates is **USD 1.83/month** including two paid Scheduler jobs, before storage, logging, traffic and tax. This checks the budget without assuming that the calculator's net charges will apply to the organisation. **AWS Lightsail Frankfurt** lists a 1 GB Linux bundle with public IPv4 at **USD 7/month**. It can host both routes and Madrid-time cron, with patching and private access managed by the operator. Cloud Run offers lower projected compute costs. Lightsail offers a fixed base price. The pilot decision depends on monitoring time, safe access and whether forecast review improves actual reserve allocation. Forecast MAE alone does not establish financial benefit.

## 7. The architecture, updated

```mermaid
flowchart LR
    R[Historical replay fixture] --> P[serving.predict and Ridge]
    W[Open-Meteo capture at 05:25] --> B[Daily batch at 05:30]
    H[Closed aggregate feed · pilot dependency] --> B
    B --> P
    P --> S[Atomic dated publication and CSV]
    S --> A[Streamlit using serving.predict]
    S --> F[Authenticated FastAPI using serving.predict]
    R --> A
    R --> F
    A --> C[Shift commander]
```

Replay and the prediction routes run locally. Organisational feed access, host scheduling registration and private cloud ingress remain pilot infrastructure.

## 8. Limits and what the stakeholder should know

The Part A MAE validates historical weather, and the replay proves software parity. A pilot must quantify forecast-time weather error, late incident reporting and the difference between the historical night group and the operational overnight shift. If any feed is missing or the model version changes, use the normal human allocation workflow and investigate the failed batch. Monitor timely publication, count coverage, district and shift MAE, alert volume and missed busy shifts. Salamanca had the largest district MAE in the Part A test, so keep its error profile visible during monitoring.

## 9. References

- Amazon Web Services. (n.d.). [Amazon Lightsail bundles and list prices](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html).
- Ayuntamiento de Madrid. (n.d.). [Accidentes de tráfico de la ciudad de Madrid](https://datos.madrid.es/dataset/300228-0-accidentes-trafico-detalle/downloads).
- European Parliament and Council. (2016). [Regulation (EU) 2016/679, Article 5](https://eur-lex.europa.eu/eli/reg/2016/679/oj).
- FastAPI. (n.d.). [API key security](https://fastapi.tiangolo.com/reference/security/).
- Google Cloud. (n.d.). [Cloud Run pricing](https://cloud.google.com/run/pricing), [Cloud Scheduler pricing](https://cloud.google.com/scheduler/pricing) and [Pricing Calculator](https://cloud.google.com/products/calculator).
- Open-Meteo. (n.d.). [Forecast API documentation](https://open-meteo.com/en/docs) and [Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api).
- Ortega, M. (2026). [L03 project brief and deployment template](https://github.com/Moises-dsci/BPS-Dsci/blob/main/docs/L03_PROJECT.md).
- Streamlit. (n.d.). [App testing](https://docs.streamlit.io/develop/concepts/app-testing).
