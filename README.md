# unit17-bps-dsci


IMPROVEMENTS AND CORRECTIONS:

Reconcile the model before piloting. The modelling notebook describes a tuned Gradient Boosting model and reports MAE 0.752; the deployment model card identifies the packaged model as Ridge and reports about 0.750. Those aren’t the same model, even if their scores are close. Pick the version to deploy, regenerate the artifact and model card from the same training run, and verify that the notebook, saved model, feature list, and reported metrics agree.

Broaden the evaluation. The test is chronological, which is appropriate, but compare against both baselines already in the notebook: the 7-day rule (MAE 0.934) and the naive-median baseline (MAE 0.844). Add rolling-origin backtests and break results down by district, shift, month, weather, and high-demand periods. Report uncertainty around those results and metrics tied to the decision—such as missed busy shifts and excess alerts—not just average count error.

Close the train/serve weather gap. The card says training used historical weather, while the pilot captures a forecast at 05:25. Forecast error can change the model’s performance. Where possible, evaluate with archived forecasts available at the actual decision time, and test weather-related performance separately. Also check how a single city-point forecast represents weather across all 21 districts.

Make the operational target and recommendation consistent. The notebook recommends an alert at 1.5 predicted crashes; the deployment card uses 1.0. Validate the threshold using a realistic cost/benefit analysis, then simulate allocations under the fixed fleet and minimum-coverage rules. A predicted crash count is not itself a number of patrols or ambulances. The brief’s severe-injury and vulnerable-user analyses are also not outputs of this deployed regression model, so present them as separate analyses or build and validate separate models.

Refresh and govern the data scope. The brief describes 2024–25 data, while the model card says training ran through August 2024 and testing ended in December 2024. Confirm the final data period and rerun evaluation with the latest completed data. Keep the crash-level target distinct from person-level records, and preserve the rule that all lagged history must be closed and available before prediction.
