from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection


async def configure_connection(connection: AsyncConnection[tuple[object, ...]]) -> None:
    await register_vector_async(connection)
    # Pool connections must be idle before their first checkout.
    await connection.commit()
