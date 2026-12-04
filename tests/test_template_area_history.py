import csv
import datetime

import hpgeom as hpg
import numpy as np
import pytest

import template_area_history as tah


def _utc(y, m, d, hh=0):
    return datetime.datetime(y, m, d, hh, tzinfo=datetime.timezone.utc)


def test_release_date_uses_earliest_ingest_date_by_default():
    dates = [_utc(2026, 5, 21, 20), _utc(2026, 5, 21, 19)]
    date, source = tah.release_date("LSSTCam/templates/DM-54432/release_02/run", dates)
    assert date == datetime.date(2026, 5, 21)
    assert source == "ingest_date"


def test_release_date_prefers_override_for_reingested_runs():
    run = "LSSTCam/templates/DM-51716/SV_225/run/DM-53107"
    assert run in tah.RUN_DATE_OVERRIDES
    date, source = tah.release_date(run, [_utc(2025, 11, 14)])
    assert date == datetime.date(2025, 7, 3)
    assert source == "announced"


def test_release_date_requires_a_date():
    with pytest.raises(ValueError):
        tah.release_date("LSSTCam/templates/DM-99999/release_01/run", [])


def test_covered_subpixels_approximates_polygon_area():
    # A 2x2 deg box at the equator has area very close to 4 deg^2.
    ra = np.array([10.0, 12.0, 12.0, 10.0])
    dec = np.array([-1.0, -1.0, 1.0, 1.0])
    nside = 1024
    pixels = tah.covered_subpixels([(ra, dec)], nside)
    area = len(pixels)*hpg.nside_to_pixel_area(nside, degrees=True)
    assert area == pytest.approx(4.0, rel=0.02)


def test_covered_subpixels_unions_overlapping_polygons():
    ra = np.array([10.0, 12.0, 12.0, 10.0])
    dec = np.array([-1.0, -1.0, 1.0, 1.0])
    one = tah.covered_subpixels([(ra, dec)], 256)
    two = tah.covered_subpixels([(ra, dec), (ra, dec)], 256)
    assert two == one


def test_area_history_accumulates_union_in_date_order():
    releases = [
        {"run": "b", "date": datetime.date(2026, 2, 1), "date_source": "ingest_date",
         "n_patches": 2, "pixels": {3, 4, 5}},
        {"run": "a", "date": datetime.date(2026, 1, 1), "date_source": "ingest_date",
         "n_patches": 3, "pixels": {1, 2, 3}},
    ]
    rows = tah.area_history("LSSTCam", "g", releases, pixel_area_sqdeg=0.5)

    assert [r["run"] for r in rows] == ["a", "b"]
    assert [r["date"] for r in rows] == ["2026-01-01", "2026-02-01"]
    assert all(r["source"] == "LSSTCam" and r["band"] == "g" for r in rows)
    assert [r["n_patches"] for r in rows] == [3, 2]
    assert [r["n_patches_cumulative"] for r in rows] == [3, 5]
    # pixel 3 is shared, so the union has 5 pixels at the second release.
    assert rows[0]["area_sqdeg"] == pytest.approx(1.5)
    assert rows[1]["area_sqdeg"] == pytest.approx(2.5)


def test_write_csv_round_trips_columns(tmp_path):
    rows = [{
        "source": "DECam", "band": "r", "date": "2026-11-25", "run": "DECam/templates/x",
        "date_source": "ingest_date", "n_patches": 10, "n_patches_cumulative": 10,
        "area_sqdeg": 12.345678,
    }]
    out = tmp_path / "hist.csv"
    tah.write_csv(rows, out)

    with open(out) as f:
        read = list(csv.DictReader(f))
    assert list(read[0]) == tah.CSV_COLUMNS
    assert read[0]["area_sqdeg"] == "12.346"
    assert read[0]["n_patches"] == "10"


def test_group_deployments_by_source_band_and_run():
    deployments = [
        {"run": "r1", "band": "g", "tract": 1, "patch": 0, "skymap": "s", "ingest_date": _utc(2026, 1, 1)},
        {"run": "r1", "band": "g", "tract": 1, "patch": 1, "skymap": "s", "ingest_date": _utc(2026, 1, 1)},
        {"run": "r1", "band": "r", "tract": 1, "patch": 0, "skymap": "s", "ingest_date": _utc(2026, 1, 1)},
        {"run": "r2", "band": "g", "tract": 2, "patch": 0, "skymap": "s", "ingest_date": _utc(2026, 2, 1)},
    ]
    grouped = tah.group_by_band_and_run(deployments)
    assert set(grouped) == {"g", "r"}
    assert set(grouped["g"]) == {"r1", "r2"}
    assert len(grouped["g"]["r1"]) == 2
    assert len(grouped["r"]["r1"]) == 1
