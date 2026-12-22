from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

import db
import repository
from db import get_db
from validation import contains_nul


router = APIRouter(prefix="/v1")


@router.get("/crops")
def list_crops(conn: Annotated[db.Connection, Depends(get_db)]) -> list[dict[str, str]]:
    return repository.list_crops(conn)


@router.get("/crops/{crop_id}")
def get_crop(crop_id: str, conn: Annotated[db.Connection, Depends(get_db)]) -> dict[str, str]:
    if contains_nul(crop_id):
        raise HTTPException(status_code=404, detail="Crop not found")
    row = repository.get_crop(conn, crop_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Crop not found")
    return row


@router.get("/soils")
def list_soils(conn: Annotated[db.Connection, Depends(get_db)]) -> list[dict[str, str | int]]:
    return repository.list_soils(conn)


@router.get("/soils/{soil_id}")
def get_soil(soil_id: str, conn: Annotated[db.Connection, Depends(get_db)]) -> dict[str, str | int]:
    if contains_nul(soil_id):
        raise HTTPException(status_code=404, detail="Soil not found")
    row = repository.get_soil(conn, soil_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Soil not found")
    return row


@router.get("/emitters")
def list_emitters(conn: Annotated[db.Connection, Depends(get_db)]) -> list[dict[str, str | float]]:
    return repository.list_emitters(conn)


@router.get("/emitters/{emitter_id}")
def get_emitter(emitter_id: str, conn: Annotated[db.Connection, Depends(get_db)]) -> dict[str, str | float]:
    if contains_nul(emitter_id):
        raise HTTPException(status_code=404, detail="Emitter not found")
    row = repository.get_emitter(conn, emitter_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Emitter not found")
    return row
