import importlib, json, os, pathlib, warnings, time
_T0 = time.perf_counter()
warnings.filterwarnings("ignore")
os.environ["TF_CPP_MIN_LOG_LEVEL"] = "3"
os.environ["CUDA_VISIBLE_DEVICES"]  = ""
os.environ["TF_ENABLE_ONEDNN_OPTS"] = "0"

def require(mod, pip=None):
    try:
        return importlib.import_module(mod)
    except ModuleNotFoundError as e:
        raise ModuleNotFoundError(
            f"Missing '{mod}'. Install: python -m pip install {pip or mod}"
        ) from e

np         = require("numpy")
pd         = require("pandas")
scipy      = require("scipy")
from scipy.optimize import minimize_scalar

matplotlib = require("matplotlib"); matplotlib.use("Agg")
plt        = importlib.import_module("matplotlib.pyplot")
gridspec   = importlib.import_module("matplotlib.gridspec")

from sklearn.ensemble        import RandomForestRegressor, ExtraTreesRegressor
from sklearn.metrics         import mean_absolute_error, mean_squared_error, r2_score
from sklearn.preprocessing   import MinMaxScaler
from sklearn.model_selection import ParameterSampler, TimeSeriesSplit

xgb    = require("xgboost")
optuna = require("optuna"); optuna.logging.set_verbosity(optuna.logging.WARNING)
shap   = require("shap")
require("statsmodels")
from statsmodels.tsa.statespace.sarimax import SARIMAX

tf         = require("tensorflow"); tf.get_logger().setLevel("ERROR")
keras      = tf.keras
Sequential = keras.models.Sequential
LSTM_L     = keras.layers.LSTM
Dense      = keras.layers.Dense
Dropout    = keras.layers.Dropout
Input      = keras.layers.Input
ES         = keras.callbacks.EarlyStopping
RLRP       = keras.callbacks.ReduceLROnPlateau
Adam       = keras.optimizers.Adam


# ─── 0. Load & engineer features ──────────────────────────────────────────────
# STAGE 1 REFACTOR (see docs/PROJECT_DOCUMENTATION.md and the retraining
# discussion): this used to read a frozen scfi_final_dataset.csv snapshot
# and re-implement feature engineering here, duplicating the SAME logic
# that lives in backend/app/forecasting/feature_engineering.py for live
# inference. Two copies of the same formulas is exactly the kind of thing
# that silently drifts apart over time (several such drifts were found and
# fixed elsewhere in this project). Retraining now pulls straight from
# Supabase through that one shared, already-verified module instead - this
# means every retrain reflects whatever's currently in scfi_weekly, not a
# stale CSV snapshot, and there is only ever one place that defines what
# "SCFI_pct_chg_4w" etc. actually mean.
SCRIPT_DIR = pathlib.Path(__file__).parent.resolve()
BACKEND_DIR = SCRIPT_DIR / "backend"

import sys
sys.path.insert(0, str(BACKEND_DIR))
from app.forecasting.feature_engineering import engineer_features  # noqa: E402

dotenv = require("dotenv", pip="python-dotenv")
dotenv.load_dotenv(BACKEND_DIR / ".env")

supabase_mod = require("supabase")
_supabase_url = os.environ.get("SUPABASE_URL", "")
_supabase_key = os.environ.get("SUPABASE_KEY", "")
if not _supabase_url or not _supabase_key:
    raise RuntimeError(
        "SUPABASE_URL/SUPABASE_KEY not found (checked backend/.env and the "
        "shell environment) - retraining needs live access to scfi_weekly."
    )

_client = supabase_mod.create_client(_supabase_url, _supabase_key)
_res = _client.table("scfi_weekly").select("*").order("date").execute()
if not _res.data:
    raise RuntimeError("scfi_weekly returned no rows - cannot retrain on empty data.")

raw_df = pd.DataFrame(_res.data)
df = engineer_features(raw_df)

print(f"Loaded {len(df)} rows | {df['date'].min().date()} → {df['date'].max().date()}")
print(f"SCFI  range: [{df['SCFI'].min():.2f}, {df['SCFI'].max():.2f}]  mean={df['SCFI'].mean():.2f}")
print(f"ΔSCFI range: [{df['DELTA_SCFI'].min():.2f}, {df['DELTA_SCFI'].max():.2f}]  mean={df['DELTA_SCFI'].mean():.2f}")
assert df.isnull().sum().sum() == 0, "Unexpected NaNs — check engineer_features() output!"

TARGET = "DELTA_SCFI"

# ── Feature sets ───────────────────────────────────────────────────────────────
ML_FEATURES = [
    # Calendar
    "year", "month", "week_of_year",
    # Exogenous levels
    "Brent_Oil", "CNY_USD", "World_PMI", "Trade_Volume_Index", "Trade_Volume_YoY",
    # Seasonal dummies
    "Q2", "Q3", "Q4",
    "Month_Feb","Month_Mar","Month_Apr","Month_May","Month_Jun",
    "Month_Jul","Month_Aug","Month_Sep","Month_Oct","Month_Nov","Month_Dec",
    # AR lags on ΔSCFI
    "DSCFI_lag1","DSCFI_lag2","DSCFI_lag3","DSCFI_lag4",
    "DSCFI_lag8","DSCFI_lag12",
    # Exogenous lags
    "Brent_Oil_lag1","Brent_Oil_lag2","Brent_Oil_lag4","Brent_Oil_lag8",
    "CNY_USD_lag1","CNY_USD_lag2","CNY_USD_lag4",
    "World_PMI_lag1","World_PMI_lag4","World_PMI_lag8",
    "Trade_Volume_Index_lag1","Trade_Volume_Index_lag4","Trade_Volume_Index_lag8",
    # Momentum
    "SCFI_pct_chg_4w","SCFI_rolling_mean4","SCFI_rolling_std4",
    # Regime
    "SCFI_z52","SCFI_dist_hi52","SCFI_dist_lo52","SCFI_regime",
    # Extended momentum (v7)
    "SCFI_rolling_mean8","SCFI_rolling_mean13","SCFI_rolling_std8",
    "SCFI_EMA4","SCFI_EMA12","SCFI_EMA4_vs_EMA12",
    # Exog rate-of-change (v7)
    "Brent_Oil_delta1","Brent_Oil_delta4","Brent_Oil_pct4",
    "World_PMI_delta1","World_PMI_delta4","World_PMI_pct4",
    "Trade_Volume_Index_delta1","Trade_Volume_Index_delta4","Trade_Volume_Index_pct4",
    "Brent_z13",
    # Interactions (v7)
    "brent_x_pmi","brent_x_cny","trade_x_pmi","DSCFI_x_regime",
]

EXOG_FEATURES = [
    "Brent_Oil","CNY_USD","World_PMI","Trade_Volume_Index","Trade_Volume_YoY",
    "Q2","Q3","Q4",
    "Month_Feb","Month_Mar","Month_Apr","Month_May","Month_Jun",
    "Month_Jul","Month_Aug","Month_Sep","Month_Oct","Month_Nov","Month_Dec",
]

SELECTABLE_FEATURES = [
    "Brent_Oil","CNY_USD","World_PMI","Trade_Volume_Index","Trade_Volume_YoY",
]

X        = df[ML_FEATURES].values
y        = df[TARGET].values
y_level  = df["SCFI"].values


# ─── FIX 2 — Expanding walk-forward CV ────────────────────────────────────────
N_SPLITS = 5
tscv  = TimeSeriesSplit(n_splits=N_SPLITS)
folds = list(tscv.split(X))

print("\n── Expanding walk-forward fold date ranges ──")
for i, (tr, val) in enumerate(folds):
    print(f"  Fold {i+1}: train {df['date'].iloc[tr[0]].date()} → "
          f"{df['date'].iloc[tr[-1]].date()} ({len(tr)}w) | "
          f"val {df['date'].iloc[val[0]].date()} → "
          f"{df['date'].iloc[val[-1]].date()} ({len(val)}w)")
print()


# ─── 1. Metrics ───────────────────────────────────────────────────────────────
def compute_metrics(y_true, y_pred, name=""):
    mae  = mean_absolute_error(y_true, y_pred)
    rmse = np.sqrt(mean_squared_error(y_true, y_pred))
    mask = np.abs(y_true) > 10
    mape = (np.mean(np.abs((y_true[mask] - y_pred[mask]) / y_true[mask])) * 100
            if mask.any() else np.nan)
    r2   = r2_score(y_true, y_pred)
    return {
        "Model":   name,
        "MAE":     round(float(mae),  2),
        "RMSE":    round(float(rmse), 2),
        "MAPE(%)": round(float(mape), 2) if not np.isnan(mape) else None,
        "R²":      round(float(r2),   4),
    }

def reconstruct_levels_cv(delta_preds, true_lag1_levels):
    return np.array(delta_preds) + np.array(true_lag1_levels)

def reconstruct_levels_forecast(delta_preds, start_level):
    return np.cumsum(delta_preds) + start_level


# ─── 2. SHAP helpers ──────────────────────────────────────────────────────────
def shap_tree(model, X_arr, feat_names):
    exp = shap.TreeExplainer(model)
    sv  = exp.shap_values(X_arr)
    return (pd.DataFrame({"Feature": feat_names, "Mean|SHAP|": np.abs(sv).mean(0)})
            .sort_values("Mean|SHAP|", ascending=False).reset_index(drop=True)), sv

def shap_lstm(predict_fn, X_bg, X_ex, feat_names):
    sl = X_bg.shape[1]
    def flat_pred(flat_X):
        return predict_fn(np.tile(flat_X[:,None,:], (1, sl, 1))).ravel()
    ke = shap.KernelExplainer(flat_pred, X_bg[:, -1, :])
    sv = ke.shap_values(X_ex[:, -1, :], nsamples=100, silent=True)
    return (pd.DataFrame({"Feature": feat_names, "Mean|SHAP|": np.abs(sv).mean(0)})
            .sort_values("Mean|SHAP|", ascending=False).reset_index(drop=True)), sv

def per_pred_shap(sv, feat_names, row_idx=-1):
    return [{"feature": f, "shap_value": round(v, 6)}
            for f, v in sorted(zip(feat_names, sv[row_idx].tolist()),
                               key=lambda x: abs(x[1]), reverse=True)]


# ─── IMPROVEMENT 2 — XGBoost: multi-fold Optuna tuning ───────────────────────
print("=" * 60)
print("  MODEL 1: XGBoost + Optuna (100 trials, ALL 5 folds)")
print("=" * 60)

def xgb_obj_multifold(trial):
    p = dict(
        n_estimators      = trial.suggest_int("n_estimators", 300, 1500),
        max_depth         = trial.suggest_int("max_depth", 2, 8),
        learning_rate     = trial.suggest_float("learning_rate", 0.003, 0.10, log=True),
        subsample         = trial.suggest_float("subsample", 0.5, 1.0),
        colsample_bytree  = trial.suggest_float("colsample_bytree", 0.4, 1.0),
        colsample_bylevel = trial.suggest_float("colsample_bylevel", 0.4, 1.0),
        min_child_weight  = trial.suggest_int("min_child_weight", 1, 20),
        reg_alpha         = trial.suggest_float("reg_alpha", 1e-4, 10.0, log=True),
        reg_lambda        = trial.suggest_float("reg_lambda", 1e-4, 10.0, log=True),
        gamma             = trial.suggest_float("gamma", 0.0, 3.0),
        random_state=42, n_jobs=-1, verbosity=0,
    )
    maes = []
    for tr, val in folds:
        m = xgb.XGBRegressor(
            **p,
            early_stopping_rounds=40,
            eval_metric="mae",
        )
        m.fit(X[tr], y[tr],
              eval_set=[(X[val], y[val])],
              verbose=False)
        dp  = m.predict(X[val])
        lp  = reconstruct_levels_cv(dp, y_level[val - 1])
        maes.append(mean_absolute_error(y_level[val], lp))
    return float(np.mean(maes))

study = optuna.create_study(direction="minimize",
                            sampler=optuna.samplers.TPESampler(seed=42))
study.optimize(xgb_obj_multifold, n_trials=100, show_progress_bar=False)

best_xgb = {**study.best_params,
            "random_state":42, "n_jobs":-1, "verbosity":0,
            "early_stopping_rounds":40, "eval_metric":"mae"}
print(f"  Best multi-fold CV level-MAE: {study.best_value:.2f}")
print(f"  Best params: {study.best_params}")

xgb_delta_preds, xgb_delta_true = [], []
xgb_level_preds, xgb_level_true = [], []
xgb_level_dates, xgb_fold_index = [], []   # NEW — per-observation CV capture for DM testing
xgb_fold_metrics = []

for fold_i, (tr, val) in enumerate(folds):
    m = xgb.XGBRegressor(**best_xgb)
    m.fit(X[tr], y[tr], eval_set=[(X[val], y[val])], verbose=False)
    dp        = m.predict(X[val])
    true_lag1 = y_level[val - 1]
    lp        = reconstruct_levels_cv(dp, true_lag1)
    xgb_delta_preds.extend(dp); xgb_delta_true.extend(y[val])
    xgb_level_preds.extend(lp); xgb_level_true.extend(y_level[val])
    xgb_level_dates.extend(df['date'].iloc[val].dt.strftime('%Y-%m-%d').tolist())      # NEW
    xgb_fold_index.extend([fold_i] * len(lp))                  # NEW
    fm = compute_metrics(y_level[val], lp, f"XGBoost Fold {fold_i+1}")
    xgb_fold_metrics.append(fm)

xgb_overall = compute_metrics(np.array(xgb_level_true), np.array(xgb_level_preds), "XGBoost")
print(f"  CV level → MAE={xgb_overall['MAE']}, RMSE={xgb_overall['RMSE']}, "
      f"MAPE={xgb_overall['MAPE(%)']}%, R²={xgb_overall['R²']}")

xgb_no_es = {k: v for k, v in best_xgb.items()
             if k not in ("early_stopping_rounds", "eval_metric")}
xgb_final = xgb.XGBRegressor(**xgb_no_es)
xgb_final.fit(X, y)

shap_df_xgb, sv_xgb = shap_tree(xgb_final, X, ML_FEATURES)
print("\n  Top 10 XGBoost SHAP:"); print(shap_df_xgb.head(10).to_string(index=False))
xgb_last_shap = per_pred_shap(sv_xgb, ML_FEATURES)


# ─── IMPROVEMENT 3 — Random Forest / ExtraTrees ───────────────────────────────
print("\n" + "=" * 60)
print("  MODEL 2: Random Forest + ExtraTrees (randomised search, 30 iters)")
print("=" * 60)

rf_param_grid = {
    "n_estimators":     [400, 600, 800, 1000],
    "max_depth":        [None, 10, 20, 30],
    "min_samples_leaf": [1, 2, 4],
    "max_features":     [0.4, 0.5, 0.6, 0.7, "sqrt"],
    "max_samples":      [0.7, 0.8, 0.9, None],
}

best_rf_mae, best_rf_params, best_rf_type = np.inf, {}, "RF"

for estimator_cls, label in [(RandomForestRegressor, "RF"),
                              (ExtraTreesRegressor,   "ET")]:
    for params in ParameterSampler(rf_param_grid, n_iter=30, random_state=42):
        safe_params = dict(params)
        fold_maes = []
        for tr, val in folds:
            try:
                m = estimator_cls(**safe_params, bootstrap=True,
                                  random_state=42, n_jobs=-1)
                m.fit(X[tr], y[tr])
            except TypeError:
                safe_params.pop("max_samples", None)
                m = estimator_cls(**safe_params, random_state=42, n_jobs=-1)
                m.fit(X[tr], y[tr])
            dp = m.predict(X[val])
            lp = reconstruct_levels_cv(dp, y_level[val - 1])
            fold_maes.append(mean_absolute_error(y_level[val], lp))
        avg_mae = float(np.mean(fold_maes))
        if avg_mae < best_rf_mae:
            best_rf_mae    = avg_mae
            best_rf_params = safe_params
            best_rf_type   = label

print(f"  Best estimator: {best_rf_type}  |  CV level-MAE: {best_rf_mae:.2f}")
print(f"  Best params: {best_rf_params}")

EstimatorCls = (RandomForestRegressor if best_rf_type == "RF"
                else ExtraTreesRegressor)

rf_level_preds, rf_level_true, rf_fold_metrics = [], [], []
rf_level_dates, rf_fold_index = [], []   # NEW — per-observation CV capture for DM testing

for fold_i, (tr, val) in enumerate(folds):
    try:
        rf = EstimatorCls(**best_rf_params, bootstrap=True,
                          random_state=42, n_jobs=-1)
        rf.fit(X[tr], y[tr])
    except TypeError:
        p2 = {k: v for k, v in best_rf_params.items() if k != "max_samples"}
        rf = EstimatorCls(**p2, random_state=42, n_jobs=-1)
        rf.fit(X[tr], y[tr])
    dp        = rf.predict(X[val])
    true_lag1 = y_level[val - 1]
    lp        = reconstruct_levels_cv(dp, true_lag1)
    rf_level_preds.extend(lp); rf_level_true.extend(y_level[val])
    rf_level_dates.extend(df['date'].iloc[val].dt.strftime('%Y-%m-%d').tolist())      # NEW
    rf_fold_index.extend([fold_i] * len(lp))                  # NEW
    fm = compute_metrics(y_level[val], lp, f"{best_rf_type} Fold {fold_i+1}")
    rf_fold_metrics.append(fm)

rf_overall = compute_metrics(np.array(rf_level_true), np.array(rf_level_preds),
                             f"{best_rf_type}")
print(f"  CV level → MAE={rf_overall['MAE']}, RMSE={rf_overall['RMSE']}, "
      f"MAPE={rf_overall['MAPE(%)']}%, R²={rf_overall['R²']}")

try:
    rf_final = EstimatorCls(**best_rf_params, bootstrap=True,
                            random_state=42, n_jobs=-1)
    rf_final.fit(X, y)
except TypeError:
    p2 = {k: v for k, v in best_rf_params.items() if k != "max_samples"}
    rf_final = EstimatorCls(**p2, random_state=42, n_jobs=-1)
    rf_final.fit(X, y)

shap_df_rf, sv_rf = shap_tree(rf_final, X, ML_FEATURES)
print(f"\n  Top 10 {best_rf_type} SHAP:"); print(shap_df_rf.head(10).to_string(index=False))
rf_last_shap = per_pred_shap(sv_rf, ML_FEATURES)


# ─── 5. SARIMAX ───────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print("  MODEL 3: SARIMAX (expanding CV, d=1)")
print("=" * 60)

y_s = df["SCFI"].values
X_s = df[EXOG_FEATURES].values

sar_level_preds, sar_level_true, sar_fold_metrics = [], [], []
sar_level_dates, sar_fold_index = [], []   # NEW — per-observation CV capture for DM testing

for fold_i, (tr, val) in enumerate(folds):
    try:
        res = SARIMAX(
            y_s[tr], exog=X_s[tr],
            order=(1,1,1), seasonal_order=(0,0,0,0),
            enforce_stationarity=True,      # FIX: stable AR roots
            enforce_invertibility=True,     # FIX: stable MA roots
        ).fit(disp=False, maxiter=500, method="lbfgs")

        # FIX: one-step-ahead evaluation over the val block, so SARIMAX is
        # scored on the same task as XGB/RF/LSTM (which get true lag-1 level).
        # append(refit=False) feeds val obs into the Kalman filter without
        # re-estimating params — each prediction uses only past data.
        res_ext = res.append(y_s[val], exog=X_s[val], refit=False)
        pred = res_ext.get_prediction(
            start=len(tr), end=len(tr) + len(val) - 1, dynamic=False
        ).predicted_mean
        pred = np.asarray(pred)

        sar_level_preds.extend(pred); sar_level_true.extend(y_s[val])
        sar_level_dates.extend(df['date'].iloc[val].dt.strftime('%Y-%m-%d').tolist())      # NEW
        sar_fold_index.extend([fold_i] * len(pred))                # NEW
        fm = compute_metrics(y_s[val], pred, f"SARIMAX Fold {fold_i+1}")
        sar_fold_metrics.append(fm)
        print(f"  Fold {fold_i+1} — MAE={fm['MAE']}")
    except Exception as e:
        print(f"  Fold {fold_i+1} failed: {e}")

sar_res_full = SARIMAX(
    y_s, exog=X_s, order=(1,1,1), seasonal_order=(0,0,0,0),
    enforce_stationarity=True, enforce_invertibility=True,
).fit(disp=False, maxiter=500, method="lbfgs")

sar_overall = compute_metrics(np.array(sar_level_true), np.array(sar_level_preds), "SARIMAX")
print(f"\n  CV → MAE={sar_overall['MAE']}, RMSE={sar_overall['RMSE']}, "
      f"MAPE={sar_overall['MAPE(%)']}%, R²={sar_overall['R²']}")

_sar_shap_fail_count = 0
def sar_predict_fn(exog_batch):
    global _sar_shap_fail_count
    preds = []
    for row in exog_batch:
        try:
            fc = sar_res_full.forecast(1, exog=row.reshape(1, -1))
            # FIX: forecast() returns ndarray for numpy-fitted models (no .iloc)
            preds.append(float(np.asarray(fc).ravel()[0]))
        except Exception as e:
            # FIX: surface failures instead of silently returning the mean,
            # which made every SHAP value 0.0
            if _sar_shap_fail_count < 3:
                print(f"  SARIMAX SHAP predict failed: {e}")
            _sar_shap_fail_count += 1
            preds.append(float(np.mean(y_s)))
    return np.array(preds)

print("  Computing SARIMAX SHAP...")
ke_sar      = shap.KernelExplainer(sar_predict_fn, X_s[-50:])
sv_sar      = ke_sar.shap_values(X_s[-20:], nsamples=80, silent=True)
shap_df_sar = (pd.DataFrame({"Feature": EXOG_FEATURES, "Mean|SHAP|": np.abs(sv_sar).mean(0)})
               .sort_values("Mean|SHAP|", ascending=False).reset_index(drop=True))
print(shap_df_sar.to_string(index=False))
sar_last_shap = per_pred_shap(sv_sar, EXOG_FEATURES)


# ─── 6. LSTM ──────────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print("  MODEL 4: LSTM (predicts ΔSCFI, expanding CV)")
print("=" * 60)

SEQ_LEN    = 12
LSTM_FEATS = ML_FEATURES

first_tr_idx = folds[0][0]
feat_sc = MinMaxScaler()
tgt_sc  = MinMaxScaler()
feat_sc.fit(df[LSTM_FEATS].values[first_tr_idx])
tgt_sc.fit(y[first_tr_idx].reshape(-1,1))

X_sc = feat_sc.transform(df[LSTM_FEATS].values)
y_sc = tgt_sc.transform(y.reshape(-1,1)).ravel()

def make_seqs(Xa, ya, sl):
    Xs, ys = [], []
    for i in range(sl, len(Xa)):
        Xs.append(Xa[i-sl:i]); ys.append(ya[i])
    return np.array(Xs), np.array(ys)

X_seq, y_seq = make_seqs(X_sc, y_sc, SEQ_LEN)
y_seq_level  = y_level[SEQ_LEN:]

def df_to_seq_idx(df_idx):
    seq_idx = df_idx - SEQ_LEN
    return seq_idx[seq_idx >= 0]

CBACKS = [
    ES(monitor="val_loss", patience=20, restore_best_weights=True),
    RLRP(monitor="val_loss", factor=0.5, patience=8, min_lr=1e-6),
]

def build_lstm(sl, nf, units=96, drop=0.2, lr=8e-4):
    m = Sequential([
        Input(shape=(sl, nf)),
        LSTM_L(units, return_sequences=True),
        Dropout(drop),
        LSTM_L(units // 2),
        Dropout(drop),
        Dense(48, activation="relu"),
        Dense(16, activation="relu"),
        Dense(1),
    ])
    m.compile(optimizer=Adam(lr), loss="mae")
    return m

lstm_level_preds, lstm_level_true, lstm_fold_metrics = [], [], []
lstm_level_dates, lstm_fold_index = [], []   # NEW — per-observation CV capture for DM testing

for fold_i, (tr, val) in enumerate(folds):
    tr_s  = df_to_seq_idx(tr)
    val_s = df_to_seq_idx(val)
    if len(tr_s) < SEQ_LEN or len(val_s) == 0:
        print(f"  Fold {fold_i+1} — skipped (not enough sequence data)")
        continue
    print(f"  Fold {fold_i+1}/{N_SPLITS} — seq_train={len(tr_s)}  seq_val={len(val_s)}")
    tf.random.set_seed(42)
    lm = build_lstm(SEQ_LEN, len(LSTM_FEATS))
    lm.fit(X_seq[tr_s], y_seq[tr_s],
           validation_data=(X_seq[val_s], y_seq[val_s]),
           epochs=250, batch_size=16, callbacks=CBACKS, verbose=0)
    ps = lm.predict(X_seq[val_s], verbose=0).ravel()
    delta_pred = tgt_sc.inverse_transform(ps.reshape(-1,1)).ravel()
    true_lag1  = y_seq_level[val_s - 1]
    lp = reconstruct_levels_cv(delta_pred, true_lag1)
    lstm_level_preds.extend(lp); lstm_level_true.extend(y_seq_level[val_s])
    # NOTE: val_s indexes the SEQUENCE arrays (X_seq/y_seq/y_seq_level), which
    # are offset by SEQ_LEN from df's own row index (y_seq_level = y_level[SEQ_LEN:]).
    # So the matching df row/date for seq-index v is v + SEQ_LEN, not v itself.
    lstm_level_dates.extend(df['date'].iloc[val_s + SEQ_LEN].dt.strftime('%Y-%m-%d').tolist())   # NEW
    lstm_fold_index.extend([fold_i] * len(lp))                           # NEW
    fm = compute_metrics(y_seq_level[val_s], lp, f"LSTM Fold {fold_i+1}")
    lstm_fold_metrics.append(fm)
    print(f"    Level MAE={fm['MAE']:.2f}  R²={fm['R²']:.4f}")

lstm_overall = compute_metrics(np.array(lstm_level_true), np.array(lstm_level_preds), "LSTM")
print(f"\n  LSTM CV → MAE={lstm_overall['MAE']}, RMSE={lstm_overall['RMSE']}, "
      f"MAPE={lstm_overall['MAPE(%)']}%, R²={lstm_overall['R²']}")

tf.random.set_seed(42)
lstm_final = build_lstm(SEQ_LEN, len(LSTM_FEATS))
lstm_final.fit(X_seq, y_seq, epochs=250, batch_size=16,
               validation_split=0.1, callbacks=CBACKS, verbose=0)

def lstm_pred_delta(X3d):
    p = lstm_final.predict(X3d, verbose=0).ravel()
    return tgt_sc.inverse_transform(p.reshape(-1,1)).ravel()

print("  Computing LSTM SHAP...")
shap_df_lstm, sv_lstm = shap_lstm(lstm_pred_delta, X_seq[-30:], X_seq[-20:], LSTM_FEATS)
print(shap_df_lstm.head(10).to_string(index=False))
lstm_last_shap = per_pred_shap(sv_lstm, LSTM_FEATS)

fig_s, ax_s = plt.subplots(figsize=(10,6)); fig_s.patch.set_facecolor("#0d1117")
ax_s.set_facecolor("#161b22")
top_l = shap_df_lstm.head(12)
ax_s.barh(top_l["Feature"][::-1], top_l["Mean|SHAP|"][::-1], color="#ffd700", alpha=0.85)
ax_s.set_title("LSTM — SHAP Feature Attribution (v8, ΔSCFI target)", color="white", fontsize=11)
ax_s.tick_params(colors="white"); ax_s.set_xlabel("Mean |SHAP value|")
ax_s.xaxis.label.set_color("white")
for sp in ax_s.spines.values(): sp.set_edgecolor("#30363d")
ax_s.grid(color="#30363d", linestyle="--", linewidth=0.5, alpha=0.7)
plt.tight_layout()
lstm_shap_png = str(SCRIPT_DIR / "SCFI_shap_lstm.png")
plt.savefig(lstm_shap_png, dpi=150, bbox_inches="tight", facecolor="#0d1117")
plt.close()
print(f"  LSTM SHAP saved → {lstm_shap_png}")


# ─── IMPROVEMENT 4 (v8) — 4-model ensemble with simplex weights ──────────────
print("\n" + "=" * 60)
print("  MODEL 5: Ensemble (XGB + RF/ET + SARIMAX + LSTM, simplex weights)")
print("=" * 60)

from scipy.optimize import minimize

# Tail-align all four prediction streams. XGB/RF cover the same CV rows;
# LSTM starts SEQ_LEN rows later; SARIMAX may lose a failed fold. Aligning
# on the common tail is a pragmatic approximation — all streams end at the
# same final validation week.
n_common = min(len(xgb_level_preds), len(rf_level_preds),
               len(sar_level_preds), len(lstm_level_preds))

P = np.column_stack([
    np.array(xgb_level_preds,  dtype=float)[-n_common:],
    np.array(rf_level_preds,   dtype=float)[-n_common:],
    np.array(sar_level_preds,  dtype=float)[-n_common:],
    np.array(lstm_level_preds, dtype=float)[-n_common:],
])
true_arr = np.array(xgb_level_true, dtype=float)[-n_common:]

MODEL_NAMES = ["XGBoost", best_rf_type, "SARIMAX", "LSTM"]

# MIN_ENSEMBLE_WEIGHT: an unconstrained simplex optimum here is legitimately
# 100% XGBoost — it beats RF/SARIMAX/LSTM on every single CV fold, so any
# weight moved off it can only raise blended error. A 10% floor per model
# is a deliberate accuracy-for-robustness tradeoff: guarantees the ensemble
# is always a genuine 4-model blend (hedges against XGBoost being wrong in
# a future regime the CV folds didn't see), at the cost of a slightly
# higher CV MAE than the unconstrained optimum.
MIN_ENSEMBLE_WEIGHT = 0.10

def ens_obj(w):
    return mean_absolute_error(true_arr, P @ w)

n_models = P.shape[1]
res_opt = minimize(
    ens_obj, x0=np.ones(n_models) / n_models, method="SLSQP",
    bounds=[(MIN_ENSEMBLE_WEIGHT, 1.0)] * n_models,
    constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1.0}],
    options={"maxiter": 500, "ftol": 1e-9},
)
w4 = res_opt.x / res_opt.x.sum()   # guard against tiny constraint-tolerance drift

# NEW — capture the Ensemble's own tail-aligned per-observation series for
# DM testing. Ensemble has no independent fold loop of its own: its
# predictions only exist over the common tail all 4 base models share
# (see the n_common/P comment above), so true/dates are sliced the same way.
ensemble_preds = (P @ w4).tolist()
ensemble_true = xgb_level_true[-n_common:]
ensemble_dates = xgb_level_dates[-n_common:]

print("  Optimal weights:")
for nm, w in zip(MODEL_NAMES, w4):
    print(f"    {nm:10s} {w:.3f}")

# Kept for JSON/back-compat: w_star = XGBoost's share of the (XGB, RF) pair
pair_sum = w4[0] + w4[1]
w_star   = float(w4[0] / pair_sum) if pair_sum > 1e-9 else 1.0

ens_preds   = P @ w4
ens_overall = compute_metrics(true_arr, ens_preds, "Ensemble (4-model)")
print(f"  CV level → MAE={ens_overall['MAE']}, RMSE={ens_overall['RMSE']}, "
      f"MAPE={ens_overall['MAPE(%)']}%, R²={ens_overall['R²']}")


# ─── 7. 1–8 Week forecasts ────────────────────────────────────────────────────
print("\n" + "=" * 60)
print("  Generating 1–8 week forecasts")
print("=" * 60)

last_row  = df.iloc[-1].copy()
last_date = df["date"].iloc[-1]
last_scfi = float(df["SCFI"].iloc[-1])

def forecast_tree_delta(model, n=8):
    row  = last_row.copy()
    prev = last_scfi
    out  = []
    for w in range(1, n+1):
        x     = np.array([row[f] for f in ML_FEATURES]).reshape(1,-1)
        delta = float(model.predict(x)[0])
        level = prev + delta
        out.append({"week": w, "forecast": round(level, 2), "delta": round(delta, 2)})
        # Cascade ΔSCFI lags
        row["DSCFI_lag12"] = row["DSCFI_lag8"]
        row["DSCFI_lag8"]  = row["DSCFI_lag4"]
        row["DSCFI_lag4"]  = row["DSCFI_lag3"]
        row["DSCFI_lag3"]  = row["DSCFI_lag2"]
        row["DSCFI_lag2"]  = row["DSCFI_lag1"]
        row["DSCFI_lag1"]  = delta
        # Update derived features
        row["SCFI_pct_chg_4w"]    = delta / (prev + 1e-9)
        row["SCFI_rolling_mean4"] = (row["SCFI_rolling_mean4"] * 3 + level) / 4
        row["SCFI_rolling_mean8"] = (row["SCFI_rolling_mean8"] * 7 + level) / 8
        row["SCFI_EMA4"]          = 0.4   * level + 0.6   * row["SCFI_EMA4"]
        row["SCFI_EMA12"]         = 0.154 * level + 0.846 * row["SCFI_EMA12"]
        row["SCFI_EMA4_vs_EMA12"] = row["SCFI_EMA4"] - row["SCFI_EMA12"]
        row["DSCFI_x_regime"]     = row["DSCFI_lag1"] * row["SCFI_regime"]
        row["brent_x_pmi"]        = row["Brent_Oil"] * row["World_PMI"]
        row["brent_x_cny"]        = row["Brent_Oil"] * row["CNY_USD"]
        row["trade_x_pmi"]        = row["Trade_Volume_Index"] * row["World_PMI"]
        # Advance calendar
        nm = int((row["month"] % 12) + 1)
        row["year"]         = int(row["year"]) + (1 if nm == 1 else 0)
        row["month"]        = nm
        row["week_of_year"] = int((row["week_of_year"] % 52) + 1)
        row["Q2"] = int(nm in [4,5,6])
        row["Q3"] = int(nm in [7,8,9])
        row["Q4"] = int(nm in [10,11,12])
        mnames = ["Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]
        for i, mn in enumerate(mnames, 2):
            row[f"Month_{mn}"] = int(nm == i)
        prev = level
    return out

def forecast_sarimax(res, n=8):
    rows  = []
    last_exog = df[EXOG_FEATURES].iloc[-1].to_dict()
    cur_m = int(df["month"].iloc[-1])
    for _ in range(n):
        cur_m = (cur_m % 12) + 1
        row = last_exog.copy()
        row["Q2"] = int(cur_m in [4,5,6])
        row["Q3"] = int(cur_m in [7,8,9])
        row["Q4"] = int(cur_m in [10,11,12])
        mnames = ["Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]
        for i, mn in enumerate(mnames, 2):
            row[f"Month_{mn}"] = int(cur_m == i)
        rows.append([row[f] for f in EXOG_FEATURES])
    fc = res.forecast(steps=n, exog=np.array(rows))
    return [{"week": w+1, "forecast": round(float(v), 2)} for w, v in enumerate(fc)]

def forecast_lstm_delta(n=8):
    seq  = X_sc[-SEQ_LEN:].copy()
    l1   = LSTM_FEATS.index("DSCFI_lag1");  l2  = LSTM_FEATS.index("DSCFI_lag2")
    l3   = LSTM_FEATS.index("DSCFI_lag3");  l4  = LSTM_FEATS.index("DSCFI_lag4")
    l8   = LSTM_FEATS.index("DSCFI_lag8");  l12 = LSTM_FEATS.index("DSCFI_lag12")
    out  = []
    prev = last_scfi
    for _ in range(n):
        ps_sc = float(lstm_final.predict(seq[None], verbose=0).ravel()[0])
        delta = float(tgt_sc.inverse_transform([[ps_sc]])[0][0])
        level = prev + delta
        out.append({"week": len(out)+1, "forecast": round(level, 2), "delta": round(delta, 2)})
        ns      = seq[-1].copy()
        ns[l12] = ns[l8]; ns[l8] = ns[l4]; ns[l4] = ns[l3]
        ns[l3]  = ns[l2]; ns[l2] = ns[l1]; ns[l1] = ps_sc
        seq  = np.vstack([seq[1:], ns[None]])
        prev = level
    return out

FORECAST_HORIZONS = [4, 8, 12]
MAX_H = max(FORECAST_HORIZONS)

# Generate once at the longest horizon; shorter horizons are just prefixes
# (same recursion produces the same first N weeks).
xgb_full  = forecast_tree_delta(xgb_final, n=MAX_H)
rf_full   = forecast_tree_delta(rf_final,  n=MAX_H)
sar_full  = forecast_sarimax(sar_res_full, n=MAX_H)
lstm_full = forecast_lstm_delta(n=MAX_H)

ens_full = [
    {
        "week": w+1,
        "forecast": round(float(
            w4[0] * xgb_full[w]["forecast"]
          + w4[1] * rf_full[w]["forecast"]
          + w4[2] * sar_full[w]["forecast"]
          + w4[3] * lstm_full[w]["forecast"]), 2)
    }
    for w in range(MAX_H)
]

multi_horizon_forecasts = {
    H: {
        "xgboost":       xgb_full[:H],
        "random_forest": rf_full[:H],
        "sarimax":       sar_full[:H],
        "lstm":          lstm_full[:H],
        "ensemble":      ens_full[:H],
    }
    for H in FORECAST_HORIZONS
}

# Old names kept alive (8-week view) so downstream plot/JSON code still works
xgb_fc, rf_fc, sar_fc, lstm_fc, ens_fc = (
    xgb_full[:8], rf_full[:8], sar_full[:8], lstm_full[:8], ens_full[:8]
)

for H in FORECAST_HORIZONS:
    print(f"\n  ── {H}-week horizon ──")
    print("  XGBoost : ", [f["forecast"] for f in xgb_full[:H]])
    print(f"  {best_rf_type:8s}: ", [f["forecast"] for f in rf_full[:H]])
    print("  SARIMAX : ", [f["forecast"] for f in sar_full[:H]])
    print("  LSTM    : ", [f["forecast"] for f in lstm_full[:H]])
    print("  Ensemble: ", [f["forecast"] for f in ens_full[:H]])


# ─── 8. Summary ───────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print("  FINAL EVALUATION SUMMARY (level-space metrics)")
print("=" * 60)
summary = pd.DataFrame([xgb_overall, rf_overall, sar_overall,
                        lstm_overall, ens_overall])
print(summary.to_string(index=False))


# ─── 9. Plots ─────────────────────────────────────────────────────────────────
COLORS = {
    "XGBoost":       "#00d4ff",
    best_rf_type:    "#39ff14",
    "SARIMAX":       "#ff6b35",
    "LSTM":          "#ffd700",
    "Ensemble":      "#ff69b4",
    "Actual":        "#ffffff",
}
BG = "#0d1117"; AX = "#161b22"; GR = "#30363d"

def style_ax(ax, title):
    ax.set_facecolor(AX); ax.title.set_color("white")
    ax.title.set_fontsize(10); ax.title.set_fontweight("bold")
    ax.tick_params(colors="white")
    ax.xaxis.label.set_color("white"); ax.yaxis.label.set_color("white")
    for sp in ax.spines.values(): sp.set_edgecolor(GR)
    ax.grid(color=GR, linestyle="--", linewidth=0.5, alpha=0.7)
    ax.set_title(title)
    ax.legend(framealpha=0.3, labelcolor="white", facecolor=AX, edgecolor=GR,
              fontsize=8)

fig = plt.figure(figsize=(24, 40)); fig.patch.set_facecolor(BG)
gs  = gridspec.GridSpec(7, 2, figure=fig, hspace=0.55, wspace=0.35)

ax1 = fig.add_subplot(gs[0, :])
ax1.plot(xgb_level_true,  label="Actual",        color=COLORS["Actual"],     lw=1.5)
ax1.plot(xgb_level_preds, label="XGBoost",       color=COLORS["XGBoost"],    lw=1.5, ls="--")
ax1.plot(rf_level_preds,  label=best_rf_type,     color=COLORS[best_rf_type], lw=1.2, ls=":")
n = min(len(xgb_level_true), len(sar_level_preds))
ax1.plot(range(n), sar_level_preds[:n], label="SARIMAX", color=COLORS["SARIMAX"], lw=1.2, ls="-.")
style_ax(ax1, "XGBoost / RF|ET / SARIMAX — Actual vs Predicted (v8 CV)")
ax1.set_xlabel("CV Observation Index"); ax1.set_ylabel("SCFI Index")

ax2 = fig.add_subplot(gs[1, :])
nl  = len(lstm_level_true)
ax2.plot(range(nl), lstm_level_true,  label="Actual", color=COLORS["Actual"], lw=1.5)
ax2.plot(range(nl), lstm_level_preds, label="LSTM",   color=COLORS["LSTM"],   lw=1.5, ls="--")
style_ax(ax2, "LSTM — Actual vs Predicted (v8 CV)")
ax2.set_xlabel("CV Observation Index"); ax2.set_ylabel("SCFI Index")

ax2b = fig.add_subplot(gs[2, :])
ax2b.plot(true_arr,       label="Actual",      color=COLORS["Actual"],      lw=1.5)
ax2b.plot(ens_preds,      label="Ensemble",    color=COLORS["Ensemble"],    lw=1.5, ls="--")
ax2b.plot(np.array(xgb_level_preds)[-n_common:], label="XGBoost",
          color=COLORS["XGBoost"],    lw=1.0, ls=":", alpha=0.6)
ax2b.plot(np.array(rf_level_preds)[-n_common:],  label=best_rf_type,
          color=COLORS[best_rf_type], lw=1.0, ls=":", alpha=0.6)
style_ax(ax2b, "Ensemble (4-model: "
         + " + ".join(f"{w:.2f}·{n}" for n, w in zip(MODEL_NAMES, w4))
         + ") — Actual vs Predicted")
ax2b.set_xlabel("CV Observation Index"); ax2b.set_ylabel("SCFI Index")

ax3   = fig.add_subplot(gs[3, 0])
mrows = [xgb_overall, rf_overall, sar_overall, lstm_overall, ens_overall]
mcols = [COLORS["XGBoost"], COLORS[best_rf_type],
         COLORS["SARIMAX"],  COLORS["LSTM"], COLORS["Ensemble"]]
xm    = np.arange(2); bw = 0.15
for i, (row, col) in enumerate(zip(mrows, mcols)):
    ax3.bar(xm + i*bw, [row["MAE"], row["RMSE"]], bw, label=row["Model"], color=col, alpha=0.85)
ax3.set_xticks(xm + bw*2); ax3.set_xticklabels(["MAE", "RMSE"])
style_ax(ax3, "MAE & RMSE — All Models (level space)"); ax3.set_ylabel("Error (SCFI pts)")

ax4     = fig.add_subplot(gs[3, 1])
r2vals  = [r["R²"] for r in mrows]
r2names = ["XGBoost", best_rf_type, "SARIMAX", "LSTM", "Ensemble"]
bars    = ax4.bar(r2names, r2vals, color=mcols, alpha=0.85)
ax4.set_ylim(max(0, min(r2vals) - 0.15), 1.1); ax4.set_ylabel("R²")
style_ax(ax4, "R² — All Models (level space)")
for b, v in zip(bars, r2vals):
    ax4.text(b.get_x() + b.get_width()/2, b.get_height() + 0.01,
             f"{v:.3f}", ha="center", color="white", fontsize=8)

for ax_idx, (shap_df, label, col) in enumerate([
    (shap_df_xgb,  "XGBoost",                  COLORS["XGBoost"]),
    (shap_df_rf,   f"{best_rf_type}",           COLORS[best_rf_type]),
    (shap_df_sar,  "SARIMAX (KernelExplainer)", COLORS["SARIMAX"]),
    (shap_df_lstm, "LSTM (KernelExplainer)",    COLORS["LSTM"]),
]):
    r, c = divmod(ax_idx, 2)
    ax   = fig.add_subplot(gs[4 + r, c])
    top  = shap_df.head(12)
    ax.barh(top["Feature"][::-1], top["Mean|SHAP|"][::-1], color=col, alpha=0.85)
    style_ax(ax, f"{label} — SHAP Feature Attribution")
    ax.set_xlabel("Mean |SHAP value|")
    ax.tick_params(axis="y", labelsize=7)

ax9   = fig.add_subplot(gs[6, :])
weeks = list(range(1, MAX_H + 1))
ax9.plot(weeks, [f["forecast"] for f in xgb_full],  label="XGBoost",  color=COLORS["XGBoost"],  marker="o", lw=1.8)
ax9.plot(weeks, [f["forecast"] for f in rf_full],   label=best_rf_type,color=COLORS[best_rf_type],marker="s",lw=1.8, ls="--")
ax9.plot(weeks, [f["forecast"] for f in sar_full],  label="SARIMAX",  color=COLORS["SARIMAX"],  marker="^", lw=1.8, ls="-.")
ax9.plot(weeks, [f["forecast"] for f in lstm_full], label="LSTM",     color=COLORS["LSTM"],     marker="D", lw=1.8, ls=":")
ax9.plot(weeks, [f["forecast"] for f in ens_full],  label="Ensemble", color=COLORS["Ensemble"], marker="*", lw=2.2, ls="-")
for H in FORECAST_HORIZONS[:-1]:   # vertical markers at the 4w and 8w horizons
    ax9.axvline(H, color="#8b949e", ls="--", lw=0.8, alpha=0.5)
    ax9.text(H, ax9.get_ylim()[1], f" {H}w", color="#8b949e", fontsize=8, va="top")
style_ax(ax9, f"1–{MAX_H} Week Forecast from {last_date.date()} (v8 — all models + ensemble)")
ax9.set_xlabel("Week Ahead"); ax9.set_ylabel("SCFI Index"); ax9.set_xticks(weeks)
ax9.axhline(last_scfi, color="#ffffff", ls=":", lw=0.8, alpha=0.5,
            label=f"Last SCFI={last_scfi:.0f}")

fig.suptitle(
    "SCFI Freight Rate Forecasting v8 — Δ-target · Expanding CV · Regime · "
    "Extended Features · Multi-fold Optuna · RF/ET Search · SARIMAX 1-step CV · 4-Model Ensemble",
    fontsize=12, fontweight="bold", color="white", y=0.999,
)

out_png = str(SCRIPT_DIR / "SCFI_model_results.png")
plt.savefig(out_png, dpi=150, bbox_inches="tight", facecolor=BG)
plt.close()
print(f"\n  Chart saved → {out_png}")

# ═══════════════════════════════════════════════════════════════════════════
# ─── SAVE MODEL ARTIFACTS ─────────────────────────────────────────────────
# Add this block to scfi_model_v3.py right before "# ─── 10. JSON output"
# (i.e. after lstm_final/xgb_final/rf_final/sar_res_full all exist, but
# before the script ends). Needs: pip install joblib
# ═══════════════════════════════════════════════════════════════════════════

import joblib

ARTIFACTS_DIR = SCRIPT_DIR / "model_artifacts"
ARTIFACTS_DIR.mkdir(exist_ok=True)

print("\n" + "=" * 60)
print("  SAVING MODEL ARTIFACTS")
print("=" * 60)

# 1. XGBoost — joblib handles sklearn-API xgboost models fine
joblib.dump(xgb_final, ARTIFACTS_DIR / "xgboost.pkl")
print(f"  Saved → {ARTIFACTS_DIR / 'xgboost.pkl'}")

# 2. Random Forest / ExtraTrees (best_rf_type tells you which one it actually is)
joblib.dump(rf_final, ARTIFACTS_DIR / "random_forest.pkl")
print(f"  Saved → {ARTIFACTS_DIR / 'random_forest.pkl'}  (actual type: {best_rf_type})")

# 3. SARIMAX — statsmodels results objects have their own .save(), use that
#    instead of joblib (joblib *can* pickle it, but .save() is the
#    statsmodels-blessed path and is more robust across versions)
sar_res_full.save(str(ARTIFACTS_DIR / "sarimax.pkl"))
print(f"  Saved → {ARTIFACTS_DIR / 'sarimax.pkl'}")

# 4. LSTM — Keras model, use its native .save() (creates a single .keras file)
lstm_final.save(str(ARTIFACTS_DIR / "lstm.keras"))
print(f"  Saved → {ARTIFACTS_DIR / 'lstm.keras'}")

# ADD THIS ↓
joblib.dump(X_seq[-30:], ARTIFACTS_DIR / "lstm_X_seq_background.pkl")
print(f"  Saved → {ARTIFACTS_DIR / 'lstm_X_seq_background.pkl'}")

# SHAP global-importance background samples (used by XGBoost/RF TreeExplainer
# and SARIMAX KernelExplainer at inference time). Without these, global SHAP
# falls back to whatever background was saved by a previous training run.
joblib.dump(X, ARTIFACTS_DIR / "X_train_full.pkl")
print(f"  Saved → {ARTIFACTS_DIR / 'X_train_full.pkl'}")
joblib.dump(X_s[-50:], ARTIFACTS_DIR / "sarimax_exog_background.pkl")
print(f"  Saved → {ARTIFACTS_DIR / 'sarimax_exog_background.pkl'}")

# 5. The scalers — CRITICAL, easy to forget. Without these, you cannot turn
#    LSTM's scaled predictions back into real SCFI numbers, and you cannot
#    scale new input data into what the LSTM expects.
joblib.dump(feat_sc, ARTIFACTS_DIR / "lstm_feature_scaler.pkl")
joblib.dump(tgt_sc,  ARTIFACTS_DIR / "lstm_target_scaler.pkl")
print(f"  Saved → {ARTIFACTS_DIR / 'lstm_feature_scaler.pkl'}")
print(f"  Saved → {ARTIFACTS_DIR / 'lstm_target_scaler.pkl'}")

# 6. Ensemble weights + which RF variant won — small enough to just be JSON
with open(ARTIFACTS_DIR / "ensemble_config.json", "w") as f:
    json.dump({
        "weights": {
            "xgboost":  round(float(w4[0]), 4),
            "rf":       round(float(w4[1]), 4),
            "sarimax":  round(float(w4[2]), 4),
            "lstm":     round(float(w4[3]), 4),
        },
        "rf_variant": best_rf_type,   # "RF" or "ET" - tells you which class to re-instantiate
    }, f, indent=2)
print(f"  Saved → {ARTIFACTS_DIR / 'ensemble_config.json'}")

# 7. Feature lists + last known row — needed to build the next prediction's
#    input vector without re-running the whole training script.
with open(ARTIFACTS_DIR / "feature_config.json", "w") as f:
    json.dump({
        "ml_features": ML_FEATURES,
        "exog_features": EXOG_FEATURES,
        "seq_len": SEQ_LEN,
        "last_scfi": last_scfi,
        "last_date": str(last_date.date()),
    }, f, indent=2)
print(f"  Saved → {ARTIFACTS_DIR / 'feature_config.json'}")

# 8. last_row is a pandas Series with NaNs/Timestamps possible - save as
#    pickle (joblib) rather than JSON to avoid serialization headaches
joblib.dump(last_row, ARTIFACTS_DIR / "last_row.pkl")
print(f"  Saved → {ARTIFACTS_DIR / 'last_row.pkl'}")

print(f"\n  All artifacts saved to: {ARTIFACTS_DIR}")

# ─── 10. JSON output ──────────────────────────────────────────────────────────
results = {
    "version": "v8",
    "fixes_applied": [
        "Fix1: first-difference target (DELTA_SCFI); CV uses 1-step anchor (no compounding); forecast uses cumsum",
        "Fix2: expanding walk-forward CV (TimeSeriesSplit, 5 folds)",
        "Fix3: regime features — 52w Z-score, distance from 52w high/low, regime label",
        "Fix4 (v8): SARIMAX — enforce stationarity/invertibility, lbfgs optimiser, "
        "one-step-ahead CV evaluation via append(refit=False) so it is scored on the "
        "same task as the ML models; SHAP predict fn handles ndarray returns",
    ],
    "improvements_applied": [
        "Imp1: extended momentum (8w/13w rolling, EMA4/12, crossover), exog rate-of-change, interaction terms, Brent Z13",
        "Imp2: XGBoost — 100-trial Optuna tuned on ALL 5 folds (not just fold 0); adds colsample_bylevel",
        f"Imp3: {best_rf_type} selected via 30-iter randomised search across RF and ExtraTrees on all 5 folds",
        "Imp4 (v8): Ensemble — 4-model simplex-weighted blend (XGB + RF/ET + SARIMAX + LSTM), "
        "SLSQP MAE minimisation (weights >= 0.10): "
        + ", ".join(f"{n}={w:.3f}" for n, w in zip(MODEL_NAMES, w4)),
    ],
    "cv_config":          {"n_splits": N_SPLITS},
    "last_training_date": str(last_date.date()),
    "data_rows":          len(df),
    "runtime_seconds":    round(time.perf_counter() - _T0, 1),
    "ensemble_weights":   {"xgboost": round(float(w4[0]), 4),
                           best_rf_type.lower(): round(float(w4[1]), 4),
                           "sarimax": round(float(w4[2]), 4),
                           "lstm":    round(float(w4[3]), 4)},
    "models": [
        {"id": "xgboost",        "label": "XGBoost",    **xgb_overall,
         "best_params": study.best_params},
        {"id": "random_forest",  "label": best_rf_type, **rf_overall,
         "best_params": best_rf_params},
        {"id": "sarimax",        "label": "SARIMAX",    **sar_overall},
        {"id": "lstm",           "label": "LSTM",       **lstm_overall},
        {"id": "ensemble",       "label": "Ensemble",   **ens_overall},
    ],
    "forecast_horizons": FORECAST_HORIZONS,
    "forecasts": {
        "xgboost":       xgb_fc,
        "random_forest": rf_fc,
        "sarimax":       sar_fc,
        "lstm":          lstm_fc,
        "ensemble":      ens_fc,
    },
    "forecasts_by_horizon": multi_horizon_forecasts,
    "shap_global": {
        "xgboost":       shap_df_xgb.to_dict("records"),
        "random_forest": shap_df_rf.to_dict("records"),
        "sarimax":       shap_df_sar.to_dict("records"),
        "lstm":          shap_df_lstm.to_dict("records"),
    },
    "shap_last_prediction": {
        "xgboost":       xgb_last_shap,
        "random_forest": rf_last_shap,
        "sarimax":       sar_last_shap,
        "lstm":          lstm_last_shap,
    },
    "selectable_features": SELECTABLE_FEATURES,
    "fold_metrics": {
        "xgboost":       xgb_fold_metrics,
        "random_forest": rf_fold_metrics,
        "sarimax":       sar_fold_metrics,
        "lstm":          lstm_fold_metrics,
    },
}

json_path = str(SCRIPT_DIR / "SCFI_model_metrics.json")
with open(json_path, "w") as f:
    json.dump(results, f, indent=2)
print(f"  JSON saved → {json_path}")

# NEW — per-observation CV predictions, for a real Diebold-Mariano (or paired
# t-test / Wilcoxon) test outside this script. fold_metrics above only has
# 5 aggregate MAE/RMSE/MAPE/R² numbers per model, which isn't enough
# observations for a meaningful paired test; this captures the actual
# (date, actual, predicted) triple behind every one of those folds instead.
def _floats(arr):
    # xgb_level_true/preds etc. are extended straight from numpy array
    # slices (np.float32/float64), which json.dump cannot serialize on its
    # own - every other JSON save in this script routes through an explicit
    # float(...) cast (see compute_metrics()) for the same reason.
    return [float(v) for v in arr]

cv_predictions = {
    "xgboost": {
        "date": [str(d) for d in xgb_level_dates],
        "actual": _floats(xgb_level_true),
        "predicted": _floats(xgb_level_preds),
        "fold": xgb_fold_index,
    },
    "random_forest": {
        "date": [str(d) for d in rf_level_dates],
        "actual": _floats(rf_level_true),
        "predicted": _floats(rf_level_preds),
        "fold": rf_fold_index,
    },
    "sarimax": {
        "date": [str(d) for d in sar_level_dates],
        "actual": _floats(sar_level_true),
        "predicted": _floats(sar_level_preds),
        "fold": sar_fold_index,
    },
    "lstm": {
        "date": [str(d) for d in lstm_level_dates],
        "actual": _floats(lstm_level_true),
        "predicted": _floats(lstm_level_preds),
        "fold": lstm_fold_index,
    },
    "ensemble": {
        "date": [str(d) for d in ensemble_dates],
        "actual": _floats(ensemble_true),
        "predicted": _floats(ensemble_preds),
        "fold": None,   # not fold-resolved — tail-aligned across all 4 base models
    },
}

cv_predictions_path = str(SCRIPT_DIR / "cv_predictions.json")
with open(cv_predictions_path, "w") as f:
    json.dump(cv_predictions, f, indent=2)
print(f"  JSON saved → {cv_predictions_path}")
print(f"  cv_predictions.json — xgb={len(xgb_level_preds)}, rf={len(rf_level_preds)}, "
      f"sar={len(sar_level_preds)}, lstm={len(lstm_level_preds)}, "
      f"ensemble={len(ensemble_preds)} observations")

elapsed = time.perf_counter() - _T0
mins, secs = divmod(elapsed, 60)
print(f"\n  Total runtime: {int(mins)}m {secs:.1f}s  ({elapsed:.1f}s)")
print("\nDone.")