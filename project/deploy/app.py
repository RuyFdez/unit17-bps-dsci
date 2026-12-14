"""Streamlit screen for the Madrid shift commander."""

import os
from datetime import datetime
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from serving import ANSWER, HERE, MADRID, SHIFTS, ContractError, daily_requests, load_model, predict, published_lookup, replay

LABELS = {SHIFTS[0]: "Mañana · 06–14", SHIFTS[1]: "Tarde · 14–22", SHIFTS[2]: "Noche histórica · 00–06 y 22–24"}

st.set_page_config(page_title="Madrid | Previsión por distrito", page_icon="📍", layout="wide")
st.markdown("""
<style>
.stApp { background: #f4f6f3; color: #172e2c; }
.block-container { max-width: 1260px; padding-top: 2rem; }
[data-testid="stMetric"] { background: #fff; border: 1px solid #dfe9e4; border-radius: 12px; padding: 14px 18px; }
[data-testid="stMetricValue"] {color: #0e534e;}
</style>
""", unsafe_allow_html=True)

st.title("Madrid · Previsión de accidentes")
st.caption("Policía Municipal y SAMUR · Vista del jefe de turno")

mode = os.environ.get("MADRID_MODE", "replay")
runtime = Path(os.environ.get("MADRID_RUNTIME", str(HERE / "runtime")))
try:
    if mode == "replay":
        day, lookup = replay()
        st.info("Demostración histórica del 26/09/2024 · Meteorología observada · No usar para asignaciones de hoy.")
    elif mode == "pilot":
        day = datetime.now(MADRID).date()
        lookup = published_lookup(runtime, day)
        st.warning("Piloto · Corte 05:30 (Madrid) · La franja nocturna conserva la agrupación histórica.")
    else:
        raise ContractError("MADRID_MODE debe ser replay o pilot.")
    _, card, districts = load_model()
except FileNotFoundError:
    st.error("No hay una publicación para hoy. Comprueba el batch de las 05:30 y usa el procedimiento habitual de planificación.")
    st.stop()
except (ContractError, OSError, ValueError, KeyError) as exc:
    st.error(f"La previsión no está disponible. {exc}")
    st.stop()

filters = st.columns(2)
district = filters[0].selectbox("Distrito", ["Todos", *districts])
shift = filters[1].selectbox("Turno", ["Todos", *SHIFTS], format_func=lambda value: LABELS.get(value, value))
rows = daily_requests(day)
if district != "Todos":
    rows = rows.loc[rows["distrito"].eq(district)]
if shift != "Todos":
    rows = rows.loc[rows["shift"].eq(shift)]
try:
    results = predict(rows, lookup).sort_values([ANSWER, "distrito", "shift"], ascending=[False, True, True])
except (ContractError, ValueError, KeyError) as exc:
    st.error(f"No se puede calcular la selección. {exc}")
    st.stop()

metrics = st.columns(3)
metrics[0].metric("Distritos × turnos", len(results))
metrics[1].metric("Accidentes previstos", f"{results[ANSWER].sum():.2f}".replace(".", ","))
metrics[2].metric("Alertas para revisar", int(results["standby_alert"].sum()))
threshold = card["standby_alert"]["threshold"]
st.caption(f"Fecha {day:%d/%m/%Y} · Aviso a partir de {threshold:g} accidente previsto por distrito y turno. "
           "La alerta orienta la revisión de refuerzos. La asignación final corresponde al jefe de turno.")

largest = results.head(10).copy()
largest["Distrito y turno"] = largest["distrito"] + " · " + largest["shift"].map({k: v.split(" · ")[0] for k, v in LABELS.items()})
largest["Alerta"] = largest["standby_alert"].map({True: "Revisar", False: "Normal"})
chart = px.bar(largest.iloc[::-1], y="Distrito y turno", x=ANSWER, color="Alerta", orientation="h",
               color_discrete_map={"Revisar": "#006862", "Normal": "#6e9590"},
               labels={ANSWER: "Accidentes previstos", "Distrito y turno": ""},
               title="Mayor demanda prevista en la selección", template="plotly_white",
               height=max(250, 100 + 28 * len(largest)))
chart.update_layout(margin=dict(l=12, r=12, b=20, t=54), legend_title_text="")
st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})

st.subheader("Detalle por distrito y turno")
display_table = pd.DataFrame({"Distrito": results["distrito"], "Turno": results["shift"].map(LABELS),
                              "Accidentes previstos": results[ANSWER], "Revisar refuerzo": results["standby_alert"]})
st.dataframe(display_table, hide_index=True, width="stretch",
             column_config={"Accidentes previstos": st.column_config.NumberColumn(format="%.3f")})
st.download_button("Descargar selección (CSV)", results.to_csv(index=False).encode("utf-8-sig"),
                   file_name=f"madrid-{day}.csv", mime="text/csv")
