from pathlib import Path

from arb.config import Settings
from arb.doctor import FAIL, run

ROOT = Path(__file__).resolve().parents[1]


def test_every_setting_is_documented_in_the_index():
    index = (ROOT / "docs" / "INDEX.md").read_text()
    missing = [n for n in Settings.model_fields if f"ARB_{n.upper()}" not in index]
    assert not missing, f"Document these in docs/INDEX.md: {missing}"


def test_env_example_only_uses_known_settings():
    known = {f"ARB_{n.upper()}" for n in Settings.model_fields}
    used = {line.split("=")[0] for line in (ROOT / ".env.example").read_text().splitlines()
            if line.startswith("ARB_")}
    assert used <= known, used - known


def test_doctor_offline_passes_without_data(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "x.duckdb", kill_switch_file=tmp_path / "K")
    rep = run(s, offline=True, echo=lambda _: None)
    fails = [c.name for c in rep.checks if c.status == FAIL]
    assert fails == ["base de datos"]  # only the missing data, everything else works


def test_doctor_flags_bad_config(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "x.duckdb", kill_switch_file=tmp_path / "K",
                 capital_usd=20, entry_apr=0.01, exit_apr=0.05)
    rep = run(s, offline=True, echo=lambda _: None)
    fails = {c.name for c in rep.checks if c.status == FAIL}
    assert {"Umbrales carry", "Tamaño por posición de carry"} <= fails
