import csv
import io

from vofa.ui.pid_tune import PidTuneDialog, PidTuningCard


def _trial(seq: int, p: float, score: float) -> dict:
    return {
        "seq": seq,
        "P": p,
        "I": 0.3,
        "D": 0.25,
        "target": 1.5,
        "source": "自动寻优",
        "start_ms": 0.0,
        "end_ms": 4000.0,
        "metrics": {
            "initial": 1.0,
            "goal": 1.5,
            "overshoot_pct": 5.0,
            "rise_s": 0.2,
            "settling_s": 0.8,
            "steady_pct": 0.4,
            "iae_pct": 3.0,
        },
        "flag": "",
        "valid": True,
        "reason": "有效",
        "score": score,
    }


def test_records_dialog_selects_best_and_exports_csv(qapp):
    card = PidTuningCard()
    card.trials = [_trial(1, 2.5, 60.0), _trial(2, 1.75, 88.0), _trial(3, 3.0, 55.0)]
    card.best = card.trials[1]
    card._last_trial = card.trials[1]

    dialog = PidTuneDialog(card)
    assert dialog.table.currentRow() == 1
    assert "P 1.75" in dialog.detail.text()

    rows = list(csv.reader(io.StringIO(dialog._csv_text())))
    assert rows[0][:4] == ["序号", "P", "I", "D"]
    assert "来源" in rows[0] and "最优" in rows[0]
    assert len(rows) == 4
    assert sum(row[12] == "★" for row in rows[1:]) == 1
    assert rows[2][12] == "★"
