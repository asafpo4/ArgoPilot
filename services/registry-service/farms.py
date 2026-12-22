from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, field_validator

import db
import repository
from db import IntegrityViolation, get_db
from validation import RequiredName, contains_nul

router = APIRouter(prefix="/v1")


class FarmCreate(BaseModel):
    name: RequiredName


class FarmUpdate(BaseModel):
    name: RequiredName | None = None

    @field_validator("name", mode="before")
    @classmethod
    def name_is_not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("name must not be null")
        return value


@router.get("/farms")
def list_farms(conn: Annotated[db.Connection, Depends(get_db)]) -> list[dict[str, str]]:
    return repository.list_farms(conn)


@router.get("/farms/{farm_id}")
def get_farm(farm_id: str, conn: Annotated[db.Connection, Depends(get_db)]) -> dict[str, str]:
    if contains_nul(farm_id):
        raise HTTPException(status_code=404, detail="Farm not found")
    row = repository.get_farm(conn, farm_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Farm not found")
    return row


@router.post("/farms", status_code=201)
def create_farm(body: FarmCreate, conn: Annotated[db.Connection, Depends(get_db)]) -> dict[str, str]:
    return repository.create_farm(conn, body.name)


@router.patch("/farms/{farm_id}")
def update_farm(
    farm_id: str, body: FarmUpdate, conn: Annotated[db.Connection, Depends(get_db)]
) -> dict[str, str]:
    if contains_nul(farm_id):
        raise HTTPException(status_code=404, detail="Farm not found")
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes:
        repository.update_farm_name(conn, farm_id, changes["name"])
    row = repository.get_farm(conn, farm_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Farm not found")
    return row


@router.delete("/farms/{farm_id}", status_code=204)
def delete_farm(farm_id: str, conn: Annotated[db.Connection, Depends(get_db)]) -> Response:
    if contains_nul(farm_id):
        raise HTTPException(status_code=404, detail="Farm not found")
    try:
        deleted = repository.delete_farm(conn, farm_id)
    except IntegrityViolation:
        # A plot still refers to this farm, so the foreign key refuses the delete.
        raise HTTPException(status_code=409, detail="Farm has plots") from None
    if not deleted:
        raise HTTPException(status_code=404, detail="Farm not found")
    return Response(status_code=204)
