"""All SQL of the registry. Functions take a db.Connection and know nothing about HTTP.

Writes commit. A constraint violation raises db.IntegrityViolation; the caller decides what it means.
"""

import uuid
from typing import Any

import db

# The plot columns, in the order the API returns them. Plot queries select these, never SELECT *.
PLOT_COLUMN_NAMES = (
    "id", "farm_id", "name", "area_m2", "crop_id", "planting_date", "soil_id",
    "row_spacing_m", "emitter_spacing_m", "emitter_id", "lat", "lon",
)
PLOT_COLUMNS = ", ".join(PLOT_COLUMN_NAMES)

# One row per plot. A plot that is deleted takes its row with it (ON DELETE CASCADE).
# IF NOT EXISTS: the table is made on first use, also in a database that was seeded before photos existed.
CREATE_PHOTO_TABLE = (
    "CREATE TABLE IF NOT EXISTS plot_photos ("
    "plot_id TEXT PRIMARY KEY REFERENCES plots(id) ON DELETE CASCADE, "
    "s3_key TEXT NOT NULL, "
    "content_type TEXT NOT NULL)"
)

# A second upload for the same plot replaces the row.
SAVE_PHOTO = (
    "INSERT INTO plot_photos (plot_id, s3_key, content_type) VALUES (:plot_id, :s3_key, :content_type) "
    "ON CONFLICT (plot_id) DO UPDATE SET s3_key = excluded.s3_key, content_type = excluded.content_type"
)

# Checked in this order: farm first, then the three catalogue ids.
REFERENCE_CHECKS = (
    ("farm", "SELECT 1 FROM farms WHERE id = :id"),
    ("crop", "SELECT 1 FROM crops WHERE id = :id"),
    ("soil", "SELECT 1 FROM soils WHERE id = :id"),
    ("emitter", "SELECT 1 FROM emitters WHERE id = :id"),
)


# Farms

def list_farms(conn: db.Connection) -> list[dict[str, Any]]:
    return conn.execute("SELECT id, name FROM farms ORDER BY id").fetchall()


def get_farm(conn: db.Connection, farm_id: str) -> dict[str, Any] | None:
    return conn.execute("SELECT id, name FROM farms WHERE id = :id", {"id": farm_id}).fetchone()


def create_farm(conn: db.Connection, name: str) -> dict[str, Any]:
    farm_id = str(uuid.uuid4())
    conn.execute("INSERT INTO farms (id, name) VALUES (:id, :name)", {"id": farm_id, "name": name})
    conn.commit()
    return {"id": farm_id, "name": name}


def update_farm_name(conn: db.Connection, farm_id: str, name: str) -> None:
    conn.execute("UPDATE farms SET name = :name WHERE id = :id", {"name": name, "id": farm_id})
    conn.commit()


def delete_farm(conn: db.Connection, farm_id: str) -> bool:
    """True if a farm was deleted. IntegrityViolation if a plot still refers to it."""
    cursor = conn.execute("DELETE FROM farms WHERE id = :id", {"id": farm_id})
    conn.commit()
    return cursor.rowcount > 0


# Plots

def list_plots(conn: db.Connection, farm_id: str | None = None) -> list[dict[str, Any]]:
    if farm_id is None:
        return conn.execute(f"SELECT {PLOT_COLUMNS} FROM plots ORDER BY id").fetchall()
    return conn.execute(
        f"SELECT {PLOT_COLUMNS} FROM plots WHERE farm_id = :farm_id ORDER BY id", {"farm_id": farm_id}
    ).fetchall()


def get_plot(conn: db.Connection, plot_id: str) -> dict[str, Any] | None:
    return conn.execute(f"SELECT {PLOT_COLUMNS} FROM plots WHERE id = :id", {"id": plot_id}).fetchone()


def missing_reference(
    conn: db.Connection, farm_id: str, crop_id: str, soil_id: str, emitter_id: str
) -> str | None:
    """The first of "farm", "crop", "soil", "emitter" whose id does not exist, or None."""
    for (kind, sql), value in zip(REFERENCE_CHECKS, (farm_id, crop_id, soil_id, emitter_id)):
        if conn.execute(sql, {"id": value}).fetchone() is None:
            return kind
    return None


def create_plot(conn: db.Connection, values: dict[str, Any]) -> dict[str, Any]:
    """Insert a plot. `values` holds every column except id. IntegrityViolation on a constraint."""
    plot = {"id": str(uuid.uuid4()), **values}
    placeholders = ", ".join(f":{name}" for name in PLOT_COLUMN_NAMES)
    conn.execute(f"INSERT INTO plots ({PLOT_COLUMNS}) VALUES ({placeholders})", plot)
    conn.commit()
    return plot


def update_plot(conn: db.Connection, plot_id: str, values: dict[str, Any]) -> bool:
    """Set every column except id. True if the plot exists. IntegrityViolation on a constraint."""
    columns = [name for name in PLOT_COLUMN_NAMES if name != "id"]
    assignments = ", ".join(f"{name} = :{name}" for name in columns)
    cursor = conn.execute(
        f"UPDATE plots SET {assignments} WHERE id = :id",
        {name: values[name] for name in columns} | {"id": plot_id},
    )
    conn.commit()
    return cursor.rowcount > 0


def delete_plot(conn: db.Connection, plot_id: str) -> bool:
    cursor = conn.execute("DELETE FROM plots WHERE id = :id", {"id": plot_id})
    conn.commit()
    return cursor.rowcount > 0


# Catalogues

def list_crops(conn: db.Connection) -> list[dict[str, Any]]:
    return conn.execute("SELECT id, name FROM crops ORDER BY id").fetchall()


def get_crop(conn: db.Connection, crop_id: str) -> dict[str, Any] | None:
    return conn.execute("SELECT id, name FROM crops WHERE id = :id", {"id": crop_id}).fetchone()


def list_soils(conn: db.Connection) -> list[dict[str, Any]]:
    return conn.execute("SELECT id, name, available_water_mm_per_m FROM soils ORDER BY id").fetchall()


def get_soil(conn: db.Connection, soil_id: str) -> dict[str, Any] | None:
    return conn.execute(
        "SELECT id, name, available_water_mm_per_m FROM soils WHERE id = :id", {"id": soil_id}
    ).fetchone()


def list_emitters(conn: db.Connection) -> list[dict[str, Any]]:
    return conn.execute("SELECT id, name, flow_lph FROM emitters ORDER BY id").fetchall()


def get_emitter(conn: db.Connection, emitter_id: str) -> dict[str, Any] | None:
    return conn.execute(
        "SELECT id, name, flow_lph FROM emitters WHERE id = :id", {"id": emitter_id}
    ).fetchone()


# Photos

def ensure_photo_table(conn: db.Connection) -> None:
    conn.execute(CREATE_PHOTO_TABLE)
    conn.commit()


def get_plot_farm_id(conn: db.Connection, plot_id: str) -> str | None:
    row = conn.execute("SELECT farm_id FROM plots WHERE id = :id", {"id": plot_id}).fetchone()
    return None if row is None else row["farm_id"]


def save_photo(conn: db.Connection, plot_id: str, s3_key: str, content_type: str) -> None:
    conn.execute(SAVE_PHOTO, {"plot_id": plot_id, "s3_key": s3_key, "content_type": content_type})
    conn.commit()


def get_photo(conn: db.Connection, plot_id: str) -> dict[str, Any] | None:
    return conn.execute(
        "SELECT s3_key, content_type FROM plot_photos WHERE plot_id = :id", {"id": plot_id}
    ).fetchone()
