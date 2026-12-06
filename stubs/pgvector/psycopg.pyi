from psycopg import AsyncConnection

async def register_vector_async(
    connection: AsyncConnection[tuple[object, ...]],
) -> None: ...
