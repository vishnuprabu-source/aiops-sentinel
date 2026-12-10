import json
import os
import pandas as pd
from sklearn.metrics import accuracy_score, classification_report
from sklearn.model_selection import train_test_split
from xgboost import XGBClassifier

DATA_PATH = "ml/data/server_metrics.csv"
MODEL_PATH = "ml/models/anomaly_model.json"
META_PATH = "ml/models/metadata.json"

FEATURES = [
    "cpu_usage_pct",
    "mem_delta_20s_mb",
    "disk_write_kbps",
    "disk_writes_iops",
    "load_1m",
]

LABEL_NAMES = {
    "0": "normal",
    "1": "memory_leak",
    "2": "ransomware",
}


def main():
    df = pd.read_csv(DATA_PATH)
    print(f"Loaded {len(df)} samples from {DATA_PATH}")
    print("\nSamples per class:")
    print(df["mode"].value_counts().to_string())

    X = df[FEATURES]
    y = df["label"]

    # Hold back 25% of rows as a hidden exam to test real accuracy
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.25, random_state=42, stratify=y
    )

    model = XGBClassifier(
        n_estimators=100,
        max_depth=4,
        learning_rate=0.1,
        eval_metric="mlogloss",
        random_state=42,
    )
    model.fit(X_train, y_train)

    preds = model.predict(X_test)
    acc = accuracy_score(y_test, preds)

    print(f"\nModel Test Accuracy: {acc * 100:.2f}%")
    print("\nDetailed Classification Report:")
    print(
        classification_report(
            y_test,
            preds,
            labels=[0, 1, 2],
            target_names=["normal", "memory_leak", "ransomware"],
        )
    )

    print("Top Features the AI Relied On:")
    importances = sorted(
        zip(FEATURES, model.feature_importances_),
        key=lambda x: x[1],
        reverse=True,
    )
    for name, score in importances:
        print(f"  - {name:18s}: {score * 100:5.1f}%")

    os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
    model.save_model(MODEL_PATH)

    with open(META_PATH, "w", encoding="utf-8") as f:
        json.dump(
            {
                "features": FEATURES,
                "label_names": LABEL_NAMES,
                "test_accuracy": round(float(acc), 4),
                "total_samples": int(len(df)),
            },
            f,
            indent=2,
        )

    print(f"\nSaved trained model to {MODEL_PATH}")
    print(f"Saved model metadata to {META_PATH}")


if __name__ == "__main__":
    main()