"""
Verify LSTM hyperparameters against the actual deployed artifact.

Run this in your project environment (wherever the trained LSTM artifact
and lstm_model.py actually live). It checks the four values currently
marked as "marketing copy" in Table 3.5:

    hidden units 128 -> 64
    dropout 0.2
    Adam optimizer, learning rate ~= 1e-3
    200 epochs, batch size 32

and prints a side-by-side comparison against what's actually saved.

Usage:
    python verify_lstm_hyperparams.py --model-path path/to/lstm_artifact --source path/to/lstm_model.py

If you don't know the exact artifact path, search for it first:
    find . -iname "*lstm*" -type f 2>/dev/null
"""

import argparse
import json
import pickle
import re
import sys


CLAIMED = {
    "hidden_units": "128 -> 64",
    "dropout": 0.2,
    "optimizer": "Adam",
    "learning_rate": 1e-3,
    "epochs": 200,
    "batch_size": 32,
}


def try_load_keras_model(path):
    """Attempt to load as a native Keras model (.h5, SavedModel dir, or .keras)."""
    try:
        import tensorflow as tf
    except ImportError:
        print("tensorflow not installed in this environment; skipping native Keras load.")
        return None

    try:
        model = tf.keras.models.load_model(path)
        return model
    except Exception as e:
        print(f"Could not load '{path}' as a native Keras model: {e}")
        return None


def try_load_pickled_wrapper(path):
    """Attempt to load as a pickled wrapper object that might contain a Keras model
    as an attribute (e.g. self.model, self._model, self.keras_model)."""
    try:
        with open(path, "rb") as f:
            obj = pickle.load(f)
    except Exception as e:
        print(f"Could not unpickle '{path}': {e}")
        return None

    for attr in ("model", "_model", "keras_model", "net", "lstm"):
        inner = getattr(obj, attr, None)
        if inner is not None and hasattr(inner, "summary"):
            print(f"Found a Keras model at wrapper attribute '.{attr}'")
            return inner

    if hasattr(obj, "summary"):
        return obj

    print("Unpickled object does not obviously contain a Keras model. "
          f"Top-level type: {type(obj)}. Attributes: {[a for a in dir(obj) if not a.startswith('_')]}")
    return None


def inspect_keras_model(model):
    print("\n--- Model architecture (model.summary()) ---")
    model.summary()

    print("\n--- Layer-by-layer config ---")
    real_units = []
    real_dropout = []
    for layer in model.layers:
        cfg = layer.get_config()
        cls = layer.__class__.__name__
        if cls == "LSTM":
            units = cfg.get("units")
            real_units.append(units)
            print(f"LSTM layer: units={units}")
        elif cls == "Dropout":
            rate = cfg.get("rate")
            real_dropout.append(rate)
            print(f"Dropout layer: rate={rate}")
        elif cls == "Dense":
            print(f"Dense layer: units={cfg.get('units')}, activation={cfg.get('activation')}")

    print("\n--- Optimizer config ---")
    try:
        opt = model.optimizer
        opt_cfg = opt.get_config()
        print(json.dumps(opt_cfg, indent=2, default=str))
        real_lr = opt_cfg.get("learning_rate")
        real_opt_name = opt.__class__.__name__
    except Exception as e:
        print(f"Could not read optimizer config (model may need recompiling first): {e}")
        real_lr, real_opt_name = None, None

    print("\n--- Comparison against claimed (marketing-copy) values ---")
    print(f"{'Field':<20}{'Claimed':<20}{'Actual':<30}{'Match?'}")
    units_str = " -> ".join(str(u) for u in real_units) if real_units else "not found"
    print(f"{'hidden_units':<20}{CLAIMED['hidden_units']:<20}{units_str:<30}"
          f"{'CHECK MANUALLY' if units_str != CLAIMED['hidden_units'].replace(' ', '') else 'yes'}")
    dropout_str = str(real_dropout[0]) if real_dropout else "not found"
    print(f"{'dropout':<20}{CLAIMED['dropout']:<20}{dropout_str:<30}"
          f"{'yes' if real_dropout and abs(real_dropout[0] - CLAIMED['dropout']) < 1e-6 else 'CHECK MANUALLY'}")
    print(f"{'optimizer':<20}{CLAIMED['optimizer']:<20}{str(real_opt_name):<30}"
          f"{'yes' if real_opt_name == CLAIMED['optimizer'] else 'CHECK MANUALLY'}")
    print(f"{'learning_rate':<20}{CLAIMED['learning_rate']:<20}{str(real_lr):<30}"
          f"{'CHECK MANUALLY (compare printed value above)'}")
    print("\nNote: epochs and batch_size are training-time parameters, not saved in the "
          "model architecture itself. See the source-code check below, or a saved "
          "History object if one exists, for those two.")


def inspect_source_for_training_params(source_path):
    print(f"\n--- Scanning '{source_path}' for literal training parameters ---")
    try:
        with open(source_path, "r", encoding="utf-8", errors="ignore") as f:
            src = f.read()
    except Exception as e:
        print(f"Could not read source file: {e}")
        return

    patterns = {
        "epochs": r"epochs\s*=\s*(\d+)",
        "batch_size": r"batch_size\s*=\s*(\d+)",
        "LSTM units": r"LSTM\s*\(\s*(?:units\s*=\s*)?(\d+)",
        "Dropout rate": r"Dropout\s*\(\s*(?:rate\s*=\s*)?([\d.]+)",
        "learning_rate": r"learning_rate\s*=\s*([\d.eE+-]+)",
        "optimizer": r"(Adam|SGD|RMSprop|Adagrad)\s*\(",
        "EarlyStopping patience": r"EarlyStopping\([^)]*patience\s*=\s*(\d+)",
    }
    for label, pattern in patterns.items():
        matches = re.findall(pattern, src)
        if matches:
            print(f"{label}: found {matches} in source")
        else:
            print(f"{label}: not found via this pattern (may use a variable, check manually)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-path", help="Path to the saved LSTM artifact (.h5, .keras, SavedModel dir, or .pkl)")
    parser.add_argument("--source", help="Path to lstm_model.py or equivalent training script")
    args = parser.parse_args()

    if not args.model_path and not args.source:
        print("Provide at least --model-path or --source. Run with -h for usage.")
        sys.exit(1)

    if args.model_path:
        model = try_load_keras_model(args.model_path)
        if model is None:
            model = try_load_pickled_wrapper(args.model_path)
        if model is not None:
            inspect_keras_model(model)
        else:
            print("\nCould not load the model by either method. If it's wrapped in a custom "
                  "class, open a Python shell, unpickle it manually, and inspect its attributes "
                  "by hand: dir(obj), then look for whatever holds the Keras model.")

    if args.source:
        inspect_source_for_training_params(args.source)

    print("\n--- Done ---")
    print("Send me the printed output (or just the mismatches) and I'll update Table 3.5 "
          "accordingly: either mark the row fully verified, or correct it to the real values "
          "the same way we corrected SARIMAX's fitting method earlier in this project.")


if __name__ == "__main__":
    main()
