# Weekly growth spend planner: ads budget and first-order discounts

A Streamlit tool a delivery growth marketing lead opens each week: load the latest cohort file, and it checks the data, says what to do this week (ads budget per market, first-order discount tier per market and channel), shows the evidence, and says when the data does not support a recommendation.

Built as part of an analytics take-home. The bundled file in `inputs/` is the take-home's synthetic sample data.

- **Run locally:** `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/streamlit run tool/app.py`
- **Deploy (Streamlit Community Cloud):** main file `tool/app.py`, Python 3.12.
- **How it works, settings, and what not to use it for:** [`tool/README.md`](tool/README.md). Every threshold and its reason: [`outputs/part3/thresholds.md`](outputs/part3/thresholds.md).
- **Experiment inputs** the tool reads: `outputs/part2/p19w_schedule_by_week.csv` (test schedule) and `outputs/part2/p16_guardrail_calibration.csv` (guardrail thresholds).
