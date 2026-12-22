"""repository.py called directly, with no HTTP.

Each test gets a fresh, seeded database. It is PostgreSQL when TEST_DATABASE_URL is set,
otherwise SQLite. The same tests run on both, so a difference between the two shows up here.
"""

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import pg_support
import repository
from db import Connection, IntegrityViolation
from pg_support import postgres_connection, sqlite_connection

FARM_1 = "b7e2c0a0-3c1d-4f0a-9a11-0c5d2e6f1001"  # Demo cooperative, 2 plots
FARM_2 = "a9c1e4b2-6f70-4d8e-a144-3f8b5c904004"  # East farm, 2 plots
PLOT_1 = "c8f3d1b0-4d2e-5a1b-8b22-1d6e3f702002"  # North block, in FARM_1
UNKNOWN = "00000000-0000-0000-0000-000000000000"


@pytest.fixture
def conn(request: pytest.FixtureRequest, tmp_path: Path, seed_db: Path) -> Iterator[Connection]:
    """A connection to a fresh seeded database. The postgres fixtures bring the safety checks."""
    if pg_support.TestEnv().TEST_DATABASE_URL:
        connection = postgres_connection(request.getfixturevalue("pg_app_url"))
    else:
        path = tmp_path / "registry.db"
        shutil.copy(seed_db, path)
        connection = sqlite_connection(path)
    yield connection
    connection.close()


def plot_values(**overrides: Any) -> dict[str, Any]:
    """Every plot column except id, valid against the seed data."""
    values: dict[str, Any] = {
        "farm_id": FARM_2,
        "name": "New block",
        "area_m2": 500.5,
        "crop_id": "tomato",
        "planting_date": "2026-05-01",
        "soil_id": "loam",
        "row_spacing_m": 1.5,
        "emitter_spacing_m": 0.4,
        "emitter_id": "dripnet-pc-1.0",
        "lat": 31.5,
        "lon": 34.5,
    }
    return values | overrides


# Farms

def test_list_farms_is_ordered_by_id(conn: Connection) -> None:
    assert [farm["id"] for farm in repository.list_farms(conn)] == [FARM_2, FARM_1]


def test_farm_round_trip(conn: Connection) -> None:
    created = repository.create_farm(conn, "North farm")

    assert repository.get_farm(conn, created["id"]) == created
    assert created["name"] == "North farm"


def test_get_unknown_farm_returns_none(conn: Connection) -> None:
    assert repository.get_farm(conn, UNKNOWN) is None


def test_farm_names_keep_their_case(conn: Connection) -> None:
    ids = [repository.create_farm(conn, name)["id"] for name in ("AbC farm", "abc farm", "ÄÖ Farm")]

    names = {farm["id"]: farm["name"] for farm in repository.list_farms(conn)}

    assert [names[farm_id] for farm_id in ids] == ["AbC farm", "abc farm", "ÄÖ Farm"]


def test_farm_without_a_name_is_refused(conn: Connection) -> None:
    with pytest.raises(IntegrityViolation):
        repository.create_farm(conn, None)  # type: ignore[arg-type]

    assert len(repository.list_farms(conn)) == 2


def test_update_farm_name(conn: Connection) -> None:
    repository.update_farm_name(conn, FARM_2, "West farm")

    assert repository.get_farm(conn, FARM_2) == {"id": FARM_2, "name": "West farm"}


def test_update_farm_name_to_null_is_refused(conn: Connection) -> None:
    with pytest.raises(IntegrityViolation):
        repository.update_farm_name(conn, FARM_2, None)  # type: ignore[arg-type]

    assert repository.get_farm(conn, FARM_2) == {"id": FARM_2, "name": "East farm"}


def test_delete_farm_without_plots(conn: Connection) -> None:
    farm = repository.create_farm(conn, "Empty farm")

    assert repository.delete_farm(conn, farm["id"]) is True
    assert repository.get_farm(conn, farm["id"]) is None


def test_delete_unknown_farm_returns_false(conn: Connection) -> None:
    assert repository.delete_farm(conn, UNKNOWN) is False


def test_delete_farm_with_plots_is_refused(conn: Connection) -> None:
    with pytest.raises(IntegrityViolation):
        repository.delete_farm(conn, FARM_1)

    assert repository.get_farm(conn, FARM_1) is not None


# Plots

def test_plot_round_trip(conn: Connection) -> None:
    created = repository.create_plot(conn, plot_values())

    assert repository.get_plot(conn, created["id"]) == created
    assert created["area_m2"] == 500.5
    assert created["planting_date"] == "2026-05-01"


def test_list_plots_returns_all_ordered_by_id(conn: Connection) -> None:
    plots = repository.list_plots(conn)

    assert len(plots) == 4
    assert [plot["id"] for plot in plots] == sorted(plot["id"] for plot in plots)


def test_list_plots_filters_by_farm(conn: Connection) -> None:
    for farm_id in (FARM_1, FARM_2):
        plots = repository.list_plots(conn, farm_id)
        assert len(plots) == 2
        assert {plot["farm_id"] for plot in plots} == {farm_id}
    assert repository.list_plots(conn, UNKNOWN) == []


def test_get_unknown_plot_returns_none(conn: Connection) -> None:
    assert repository.get_plot(conn, UNKNOWN) is None


def test_plot_names_are_case_sensitive_within_a_farm(conn: Connection) -> None:
    # "North block" exists in FARM_1. Only the exact same name is a duplicate.
    lower = repository.create_plot(conn, plot_values(farm_id=FARM_1, name="north block"))
    upper = repository.create_plot(conn, plot_values(farm_id=FARM_1, name="NORTH BLOCK"))

    assert repository.get_plot(conn, lower["id"])["name"] == "north block"
    assert repository.get_plot(conn, upper["id"])["name"] == "NORTH BLOCK"
    assert len(repository.list_plots(conn, FARM_1)) == 4


def test_duplicate_plot_name_in_the_same_farm_is_refused(conn: Connection) -> None:
    with pytest.raises(IntegrityViolation):
        repository.create_plot(conn, plot_values(farm_id=FARM_1, name="North block"))

    assert len(repository.list_plots(conn)) == 4


def test_same_plot_name_in_another_farm_is_allowed(conn: Connection) -> None:
    created = repository.create_plot(conn, plot_values(farm_id=FARM_2, name="North block"))

    assert repository.get_plot(conn, created["id"]) is not None


@pytest.mark.parametrize(
    "overrides",
    [
        {"farm_id": UNKNOWN},
        {"crop_id": "no-such-crop"},
        {"soil_id": "no-such-soil"},
        {"emitter_id": "no-such-emitter"},
    ],
)
def test_plot_with_an_unknown_reference_is_refused(conn: Connection, overrides: dict[str, Any]) -> None:
    with pytest.raises(IntegrityViolation):
        repository.create_plot(conn, plot_values(**overrides))

    assert len(repository.list_plots(conn)) == 4


@pytest.mark.parametrize("column", sorted(set(repository.PLOT_COLUMN_NAMES) - {"id"}))
def test_plot_with_a_null_column_is_refused(conn: Connection, column: str) -> None:
    with pytest.raises(IntegrityViolation):
        repository.create_plot(conn, plot_values(**{column: None}))

    assert len(repository.list_plots(conn)) == 4


def test_connection_is_usable_after_a_refused_write(conn: Connection) -> None:
    with pytest.raises(IntegrityViolation):
        repository.create_plot(conn, plot_values(farm_id=UNKNOWN))

    assert repository.create_plot(conn, plot_values())["name"] == "New block"


def test_update_plot(conn: Connection) -> None:
    plot = repository.get_plot(conn, PLOT_1)
    assert plot is not None

    assert repository.update_plot(conn, PLOT_1, {**plot, "name": "Renamed", "area_m2": 1234.5}) is True

    assert repository.get_plot(conn, PLOT_1) == {**plot, "name": "Renamed", "area_m2": 1234.5}


def test_update_unknown_plot_returns_false(conn: Connection) -> None:
    assert repository.update_plot(conn, UNKNOWN, plot_values()) is False


def test_update_plot_to_a_duplicate_name_is_refused(conn: Connection) -> None:
    plot = repository.get_plot(conn, PLOT_1)
    assert plot is not None

    with pytest.raises(IntegrityViolation):
        repository.update_plot(conn, PLOT_1, {**plot, "name": "East block"})

    assert repository.get_plot(conn, PLOT_1) == plot


def test_delete_plot(conn: Connection) -> None:
    assert repository.delete_plot(conn, PLOT_1) is True
    assert repository.get_plot(conn, PLOT_1) is None
    assert repository.delete_plot(conn, PLOT_1) is False


def test_missing_reference_names_the_first_unknown_one(conn: Connection) -> None:
    def check(farm: str = FARM_1, crop: str = "tomato", soil: str = "loam", emitter: str = "dripnet-pc-1.0"):
        return repository.missing_reference(conn, farm, crop, soil, emitter)

    assert check() is None
    assert check(soil="x") == "soil"
    assert check(crop="x") == "crop"
    assert check(emitter="x") == "emitter"
    assert check(farm=UNKNOWN, crop="x", soil="x", emitter="x") == "farm"


# Catalogues

def test_catalogue_lists_match_the_seed_data(conn: Connection) -> None:
    assert [crop["id"] for crop in repository.list_crops(conn)] == ["bell-pepper", "tomato"]
    assert [soil["id"] for soil in repository.list_soils(conn)] == ["clay-loam", "loam", "sand"]
    assert [emitter["flow_lph"] for emitter in repository.list_emitters(conn)] == [0.6, 1.0, 1.6, 2.0]


def test_catalogue_round_trips(conn: Connection) -> None:
    assert repository.get_crop(conn, "tomato") == {"id": "tomato", "name": "Tomato"}
    assert repository.get_soil(conn, "sand") == {
        "id": "sand", "name": "Sand", "available_water_mm_per_m": 83,
    }
    assert repository.get_emitter(conn, "dripnet-pc-1.6") == {
        "id": "dripnet-pc-1.6", "name": "DripNet PC", "flow_lph": 1.6,
    }


def test_catalogue_ids_are_case_sensitive(conn: Connection) -> None:
    assert repository.get_crop(conn, "Tomato") is None
    assert repository.get_soil(conn, "SAND") is None
    assert repository.get_emitter(conn, "DripNet-PC-1.6") is None


# Photos

def test_photo_round_trip_and_replace(conn: Connection) -> None:
    repository.ensure_photo_table(conn)
    repository.ensure_photo_table(conn)  # A second call changes nothing.
    assert repository.get_photo(conn, PLOT_1) is None

    repository.save_photo(conn, PLOT_1, "farm/plot/photo", "image/png")
    assert repository.get_photo(conn, PLOT_1) == {"s3_key": "farm/plot/photo", "content_type": "image/png"}

    repository.save_photo(conn, PLOT_1, "farm/plot/photo", "image/jpeg")
    assert repository.get_photo(conn, PLOT_1) == {"s3_key": "farm/plot/photo", "content_type": "image/jpeg"}


def test_photo_for_an_unknown_plot_is_refused(conn: Connection) -> None:
    repository.ensure_photo_table(conn)

    with pytest.raises(IntegrityViolation):
        repository.save_photo(conn, UNKNOWN, "key", "image/png")


def test_deleting_a_plot_deletes_its_photo(conn: Connection) -> None:
    repository.ensure_photo_table(conn)
    repository.save_photo(conn, PLOT_1, "key", "image/png")

    repository.delete_plot(conn, PLOT_1)

    assert repository.get_photo(conn, PLOT_1) is None


def test_get_plot_farm_id(conn: Connection) -> None:
    assert repository.get_plot_farm_id(conn, PLOT_1) == FARM_1
    assert repository.get_plot_farm_id(conn, UNKNOWN) is None
