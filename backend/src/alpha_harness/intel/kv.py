"""Small JSON values kept in the preference table: AQP drafts and ledger, SPC submit log."""

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from ..db.models import Preference

if TYPE_CHECKING:
    from ..db.sqlite import Database


async def get(db: Database, key: str, default: Any = None) -> Any:
    async with db.session() as session:
        row = await session.scalar(select(Preference).where(Preference.key == key))
    return default if row is None else row.value


async def put(db: Database, key: str, value: Any) -> None:
    async with db.session() as session:
        await session.merge(Preference(key=key, value=value))
