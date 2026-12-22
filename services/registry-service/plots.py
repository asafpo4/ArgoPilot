from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, field_validator

import db
import repository
from db import IntegrityViolation, get_db
from validation import (
    Latitude,
    Longitude,
    PlantingDate,
    PositiveNumber,
    RequiredName,
    StoredText,
    contains_nul,
)

router = APIRouter(prefix="/v1")

DUPLICATE_NAME_DETAIL = "Plot name already exists in this farm"

REFERENCE_ERRORS = {
    "farm": (404, "Farm not found"),
    "crop": (422, "Unknown crop"),
    "soil": (422, "Unknown soil"),
    "emitter": (422, "Unknown emitter"),
}


class PlotCreate(BaseModel):
    farm_id: StoredText
    name: RequiredName
    area_m2: PositiveNumber
    crop_id: StoredText
    planting_date: PlantingDate
    soil_id: StoredText
    row_spacing_m: PositiveNumber
    emitter_spacing_m: PositiveNumber
    emitter_id: StoredText
    lat: Latitude
    lon: Longitude


class PlotUpdate(BaseModel):
    farm_id: StoredText | None = None
    name: RequiredName | None = None
    area_m2: PositiveNumber | None = None
    crop_id: StoredText | None = None
    planting_date: PlantingDate | None = None
    soil_id: StoredText | None = None
    row_spacing_m: PositiveNumber | None = None
    emitter_spacing_m: PositiveNumber | None = None
    emitter_id: StoredText | None = None
    lat: Latitude | None = None
    lon: Longitude | None = None

    @field_validator("*", mode="before")
    @classmethod
    def field_is_not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("field must not be null")
        return value


def check_references(
    conn: db.Connection, farm_id: str, crop_id: str, soil_id: str, emitter_id: str
) -> None:
    missing = repository.missing_reference(conn, farm_id, crop_id, soil_id, emitter_id)
    if missing is not None:
        status, detail = REFERENCE_ERRORS[missing]
        raise HTTPException(status_code=status, detail=detail)


@router.get("/plots")
def list_plots(
    conn: Annotated[db.Connection, Depends(get_db)], farm_id: str | None = None
) -> list[dict[str, str | float]]:
    if farm_id is not None and contains_nul(farm_id):
        return []
    return repository.list_plots(conn, farm_id)


@router.get("/plots/{plot_id}")
def get_plot(plot_id: str, conn: Annotated[db.Connection, Depends(get_db)]) -> dict[str, str | float]:
    if contains_nul(plot_id):
        raise HTTPException(status_code=404, detail="Plot not found")
    row = repository.get_plot(conn, plot_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Plot not found")
    return row


@router.post("/plots", status_code=201)
def create_plot(body: PlotCreate, conn: Annotated[db.Connection, Depends(get_db)]) -> dict[str, str | float]:
    check_references(conn, body.farm_id, body.crop_id, body.soil_id, body.emitter_id)
    try:
        return repository.create_plot(conn, body.model_dump())
    except IntegrityViolation:
        # The write failed. Check the references again, in case one was removed after the first check.
        check_references(conn, body.farm_id, body.crop_id, body.soil_id, body.emitter_id)
        raise HTTPException(status_code=409, detail=DUPLICATE_NAME_DETAIL) from None


@router.patch("/plots/{plot_id}")
def update_plot(
    plot_id: str, body: PlotUpdate, conn: Annotated[db.Connection, Depends(get_db)]
) -> dict[str, str | float]:
    if contains_nul(plot_id):
        raise HTTPException(status_code=404, detail="Plot not found")
    row = repository.get_plot(conn, plot_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Plot not found")
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return row
    merged = {**row, **changes}
    check_references(conn, merged["farm_id"], merged["crop_id"], merged["soil_id"], merged["emitter_id"])
    try:
        found = repository.update_plot(conn, plot_id, merged)
    except IntegrityViolation:
        check_references(conn, merged["farm_id"], merged["crop_id"], merged["soil_id"], merged["emitter_id"])
        raise HTTPException(status_code=409, detail=DUPLICATE_NAME_DETAIL) from None
    if not found:
        raise HTTPException(status_code=404, detail="Plot not found")
    return merged


@router.delete("/plots/{plot_id}", status_code=204)
def delete_plot(plot_id: str, conn: Annotated[db.Connection, Depends(get_db)]) -> Response:
    if contains_nul(plot_id):
        raise HTTPException(status_code=404, detail="Plot not found")
    if not repository.delete_plot(conn, plot_id):
        raise HTTPException(status_code=404, detail="Plot not found")
    return Response(status_code=204)
