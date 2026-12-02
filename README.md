# Weekly growth spend planner: ads budget and first-order discounts

A Streamlit tool a delivery growth marketing lead opens each week: load the latest cohort file, and it checks the data and gives, for every market (ads budget) and every market and channel (first-order discount tier), what the data says (sized, with its evidence, assumptions and a label: supported by evidence, scenario needing validation, emerging or withheld) and what to do this week, including an EUR ads budget per market. It says when the data does not support a recommendation. The experiment it plans around is the Paid ads switchback test.

Built as part of an analytics take-home. The bundled file in `inputs/` is the take-home's synthetic sample data.

- **Run locally:** `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/streamlit run tool/app.py`
- **Deploy (Streamlit Community Cloud):** main file `tool/app.py`, Python 3.12.
- **How to use it:** [`tool/README.md`](tool/README.md). Every check, rule and setting: [`tool/REFERENCE.md`](tool/REFERENCE.md). Every threshold and its reason: [`outputs/part3/thresholds.md`](outputs/part3/thresholds.md).
- **Experiment inputs** the tool reads: `outputs/part2/p19w_schedule_by_week.csv` (test schedule) and `outputs/part2/p16_guardrail_calibration.csv` (guardrail thresholds).
