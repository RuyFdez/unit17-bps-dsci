# Deployment of the Madrid district-shift crash forecast

## 0. Summary

The Shift Operations Commander can review 63 Ridge forecasts at the 05:30 Madrid briefing, then filter the same estimates in Streamlit. The deployment was verified locally using an historical day and a simulated scheduled run. The operating profile is two short scheduled tasks and one private web app. Its indicative cloud compute cost is about USD 1.18/month on Google Cloud before credits and ancillary charges, or USD 7/month for an AWS single-instance option. Live operation needs closed incident counts supplied at the cutoff and a review of the target’s historical overnight definition.

## 1. Who uses it, when, and through which route

The Police and SAMUR shift commander has a scheduled allocation decision. A pre-briefing task captures Open-Meteo at 05:25. The 05:30 batch writes the day’s district and shift predictions and a CSV for audit. Streamlit supports someone reading the briefing, sorting reserve alerts and checking a district or shift on demand. A REST route would serve a machine integration. The current workflow has a human user and a file-based batch, so it uses Streamlit as the on-demand route. Alerts flag flexible reserve decisions for human review and do not assign resources.

## 2. The serving contract

The user supplies `date`, `distrito` and `shift` only. An example is `2024-09-26,SALAMANCA,Afternoon (14-22)`. In the replay, Ridge returns approximately `1.942234723904419` expected crashes and `standby_alert=True`. The display rounds to three decimals and CSV retains the numerical precision. Both routes use the Part A zero floor and the card’s 1.0 scenario threshold. The threshold is based on academic assumptions about missed and unneeded alerts.

| Source | Inputs and timing |
|---|---|
| Request | `distrito`, `shift` and an ISO calendar date, all known during the briefing |
| Computed from the request | `is_weekend`, `is_weekend_night`, `dow_sin`, `dow_cos`, `month_sin`, `month_cos`, using the notebook’s local calendar convention |
| Weather capture | `precip_mm` and `temp_mean_c` from one Madrid forecast captured before 05:30; `is_rainy_shift` uses `precip_mm > 2` |
| Closed history | Same-shift 1-, 7- and 14-day lags; 7- and 28-day means; 28-day sample standard deviation; 28-day vulnerable-crash mean. Every input date precedes the target date. |
| Both sources | `rain_x_roll28` multiplies shift precipitation by the prior 28-day crash mean. |

The pilot expects an aggregate CSV `runtime/history/YYYY-MM-DD.csv`, where the filename is the **forecast day**. It contains exactly 1,764 rows for the prior 28 calendar days × districts × shifts, including genuine zero-count rows. Its columns are `date,distrito,shift,crash_count,vulnerable_crashes`. Place the completed CSV first and publish its sibling `YYYY-MM-DD.json` second. The JSON keys are `date`, `closed_through` (the previous local date), `available_at` (ISO timestamp with offset, between midnight and the cutoff), and `sha256` (the CSV byte digest). `capture-weather` produces `runtime/weather/YYYY-MM-DD.json`. The model uses `06–14`, `14–22` and the notebook’s night bucket `00–06 plus 22–24` on one calendar date. A continuous operational night requires a new aligned training and evaluation run.

## 3. Files and how to run them

`serving.py` holds the contract, feature reconstruction, `predict()`, the scheduled weather capture and batch. `app.py` calls the same function. The adjacent model card records input order, model versions and the alert rule, and the Ridge pipeline stays at `../model.joblib`. `demo/` holds the aggregated historical snapshot and reference outputs. `sample_requests.csv` covers 15 selections. `verify_deployment.py` runs batch and Streamlit checks. `register-schedule.ps1` provides the Windows task definitions.

From `project/deploy/`, with Python 3.12:

```powershell
python -m pip install -r requirements.txt
python serving.py replay --output answers-replay.csv
python serving.py replay --requests sample_requests.csv --output answers-sample.csv
python -m unittest -v verify_deployment
python -m streamlit run app.py --server.address 127.0.0.1 --browser.gatherUsageStats false
```

To configure the Windows pilot on a host set to Madrid time, preview with `.\register-schedule.ps1 -Python (Get-Command python).Source -Preview`. Run the same command without `-Preview` to register the two tasks. They run under the logged-in user. The underlying commands are `python serving.py capture-weather` and `python serving.py daily`. For the app, set `$env:MADRID_MODE = 'pilot'` before launching Streamlit. The default runtime directory is beside `serving.py`. When using another location, give the scheduler `-Runtime` and set `MADRID_RUNTIME` in the Streamlit process to match. The local delivery uses replay mode. Pilot scheduling requires an actual aggregate incident feed and a host that is running at the scheduled times.

## 4. Proof that it works

The fixture uses the Part A notebook’s preparation code and its saved Ridge. Its regenerated holdout reproduces the notebook’s MAE of `0.749976469496113` across 9,072 district-shifts. On 26 September 2024, the full batch and Streamlit matched all 63 notebook forecasts within `6.66e-16` crashes and matched every Boolean standby alert. The 15-row batch matched within `4.44e-16`; the filtered Salamanca afternoon matched exactly. The acceptance tolerance is `1e-12` with zero relative tolerance. The scheduled-route test freezes the clock, verifies the pre-cutoff capture and the 05:30 publication, checks the same predictions through the published input snapshot, then retries safely. Stale or incomplete inputs are rejected.

| Invalid request | Response |
|---|---|
| Invented district | Distrito desconocido |
| Invalid shift | Turno desconocido |
| Day in `DD/MM/YYYY` format | ISO date required |
| Well-formed date outside the loaded publication | Date not available |
| Duplicate district-shift request | Duplicate requests refused |

The deployment uses a CSV CLI and Streamlit. The applicable evidence is a failed CLI status or a readable app error. The automated test reads the rendered Streamlit table and applies the district and shift filters. [Streamlit screenshot](app.jpg) · [Verification log](evidence/verification.txt) · [Expected notebook forecasts](demo/notebook_predictions.csv)

## 5. Security and data protection

| Risk | Implemented control and pilot control |
|---|---|
| Stale or incomplete inputs | Cutoff checks, all 28 prior days, complete 21-district × 3-shift grid, and no fabricated zero rows |
| Changed feed or model | File digest checks, input order verified against the model card, an atomic publication with its model digest, and a trusted local model package |
| Unauthorised access | Bind the local app to loopback. A cloud pilot would require private ingress, organisational sign-on and a least-privilege job identity. |
| Unnecessary disclosure | The service ingests district-shift counts and weather. It avoids names, precise locations and incident-level records. Record job status, run time, date, row count and version. Limit logs and runtime files to authorised staff. |

For pilot governance, keep the approved aggregate files and backups in a chosen EU region, and have the organisation set access and retention before using any internal data. The GDPR data-minimisation principle applies to any upstream processing of personal data. The demo package contains aggregates. It excludes the original police rows and production credentials.

## 6. Cloud and cost

Planning estimate in USD for 30 days, before taxes, free allowances and ancillary services. In **Google Cloud Belgium (`europe-west1`)**, use Cloud Run Jobs and Scheduler for two one-minute runs per day, 1 vCPU and 0.5 GiB. At published Tier 1 rates that is about **$0.07** compute and **$0.20** for two Scheduler jobs at the paid list rate. A Cloud Run service for Streamlit at 1 vCPU and 0.5 GiB, with two ten-minute active sessions per day and zero idle instances, is about **$0.91** compute and negligible request charges. The rough subtotal is **$1.18**. The design needs a private Cloud Storage location for publication, access management and logs. These are additional variables. In **AWS Lightsail Frankfurt**, run the batch from `cron` set to Madrid time and Streamlit as a private service on the same Linux instance. The 1 GB public-IPv4 Linux bundle is **$7/month** at list price. The operator must maintain the host and use private access or authentication rather than expose the app directly. The figures are calculated from published list rates and can be entered in the linked estimate tools.

## 7. The architecture, updated

```mermaid
flowchart LR
    R[Historical replay fixture] --> P[serving.predict and Ridge]
    W[Open-Meteo capture at 05:25] --> B[Daily batch at 05:30]
    H[Closed aggregate feed · pilot dependency] --> B
    B --> P
    P --> S[Atomic dated publication and CSV]
    S --> A[Streamlit filters using serving.predict]
    R --> A
    A --> C[Shift commander]
```

Replay and the prediction routes run locally. Organisational feed access, host scheduling registration and private cloud ingress remain pilot infrastructure.

## 8. Limits and what the stakeholder should know

The Part A MAE validates historical weather, and the replay proves software parity. A pilot must quantify forecast-time weather error, late incident reporting and the difference between the historical night group and the operational overnight shift. If any feed is missing or the model version changes, use the normal human allocation workflow and investigate the failed batch. Monitor timely publication, count coverage, district and shift MAE, alert volume and missed busy shifts. Salamanca had the largest district MAE in the Part A test, so keep its error profile visible during monitoring.

## 9. References

- Amazon Web Services. (n.d.). [Amazon Lightsail bundles and list prices](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html).
- Ayuntamiento de Madrid. (n.d.). [Accidentes de tráfico de la ciudad de Madrid](https://datos.madrid.es/dataset/300228-0-accidentes-trafico-detalle/downloads).
- European Parliament and Council. (2016). [Regulation (EU) 2016/679, Article 5](https://eur-lex.europa.eu/eli/reg/2016/679/oj).
- Google Cloud. (n.d.). [Cloud Run pricing](https://cloud.google.com/run/pricing), [Cloud Scheduler pricing](https://cloud.google.com/scheduler/pricing) and [Pricing Calculator](https://cloud.google.com/products/calculator).
- Open-Meteo. (n.d.). [Forecast API documentation](https://open-meteo.com/en/docs) and [Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api).
- Ortega, M. (2026). [L03 project brief and deployment template](https://github.com/Moises-dsci/BPS-Dsci/blob/main/docs/L03_PROJECT.md).
- Streamlit. (n.d.). [App testing](https://docs.streamlit.io/develop/concepts/app-testing).
