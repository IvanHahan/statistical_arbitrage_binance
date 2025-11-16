"""Clean database and initialize with new schema.

This script will:
1. Drop all existing tables
2. Run Alembic migrations to create positions tables
3. Optionally recreate other tables if needed
"""

import asyncio
import os
import sys
from pathlib import Path

import asyncpg
from loguru import logger

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))


async def clean_database(
    host: str = "localhost",
    port: int = 5432,
    database: str = "trading_db",
    user: str = "postgres",
    password: str = "postgres",
):
    """Drop all tables and schemas from the database.

    Args:
        host: Database host
        port: Database port
        database: Database name
        user: Database user
        password: Database password
    """
    logger.info(f"Connecting to database {database} at {host}:{port}")

    try:
        conn = await asyncpg.connect(
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
        )

        logger.warning("Dropping all tables and schemas...")

        # Drop trading schema cascade (removes all tables in it)
        await conn.execute("DROP SCHEMA IF EXISTS trading CASCADE;")
        logger.info("Dropped trading schema")

        # Drop positions tables if they exist in public schema
        await conn.execute("DROP TABLE IF EXISTS position_legs CASCADE;")
        await conn.execute("DROP TABLE IF EXISTS positions CASCADE;")
        logger.info("Dropped positions tables from public schema")

        # Drop alembic version table to start fresh
        await conn.execute("DROP TABLE IF EXISTS alembic_version CASCADE;")
        logger.info("Dropped alembic_version table")

        logger.success("Database cleaned successfully!")

        await conn.close()

    except Exception as e:
        logger.error(f"Failed to clean database: {e}")
        raise


async def verify_clean(
    host: str = "localhost",
    port: int = 5432,
    database: str = "trading_db",
    user: str = "postgres",
    password: str = "postgres",
):
    """Verify that database is clean.

    Args:
        host: Database host
        port: Database port
        database: Database name
        user: Database user
        password: Database password
    """
    try:
        conn = await asyncpg.connect(
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
        )

        # List all tables
        tables = await conn.fetch(
            """
            SELECT schemaname, tablename 
            FROM pg_tables 
            WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
            ORDER BY schemaname, tablename;
            """
        )

        if tables:
            logger.warning(f"Found {len(tables)} remaining tables:")
            for table in tables:
                logger.info(f"  - {table['schemaname']}.{table['tablename']}")
        else:
            logger.success("Database is clean - no user tables found")

        # List all schemas
        schemas = await conn.fetch(
            """
            SELECT schema_name 
            FROM information_schema.schemata 
            WHERE schema_name NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
            ORDER BY schema_name;
            """
        )

        if schemas:
            logger.info(f"Found {len(schemas)} user schemas:")
            for schema in schemas:
                logger.info(f"  - {schema['schema_name']}")

        await conn.close()

    except Exception as e:
        logger.error(f"Failed to verify database: {e}")
        raise


def run_alembic_upgrade():
    """Run Alembic migrations to create new tables."""
    import subprocess

    logger.info("Running Alembic migrations...")

    try:
        result = subprocess.run(
            ["alembic", "upgrade", "head"],
            cwd=project_root,
            capture_output=True,
            text=True,
        )

        if result.returncode == 0:
            logger.success("Alembic migrations completed successfully!")
            logger.info(result.stdout)
        else:
            logger.error(f"Alembic migrations failed: {result.stderr}")
            raise RuntimeError("Alembic migration failed")

    except FileNotFoundError:
        logger.error("Alembic not found. Install it with: pip install alembic")
        logger.info("Attempting to use Python module...")

        try:
            result = subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=project_root,
                capture_output=True,
                text=True,
            )

            if result.returncode == 0:
                logger.success("Alembic migrations completed successfully!")
                logger.info(result.stdout)
            else:
                logger.error(f"Alembic migrations failed: {result.stderr}")
                raise RuntimeError("Alembic migration failed")
        except Exception as e:
            logger.error(f"Failed to run Alembic: {e}")
            raise


async def verify_new_tables(
    host: str = "localhost",
    port: int = 5432,
    database: str = "trading_db",
    user: str = "postgres",
    password: str = "postgres",
):
    """Verify that new positions tables were created.

    Args:
        host: Database host
        port: Database port
        database: Database name
        user: Database user
        password: Database password
    """
    try:
        conn = await asyncpg.connect(
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
        )

        # Check for positions table
        positions_exists = await conn.fetchval(
            """
            SELECT EXISTS (
                SELECT FROM information_schema.tables 
                WHERE table_schema = 'public' 
                AND table_name = 'positions'
            );
            """
        )

        # Check for position_legs table
        legs_exists = await conn.fetchval(
            """
            SELECT EXISTS (
                SELECT FROM information_schema.tables 
                WHERE table_schema = 'public' 
                AND table_name = 'position_legs'
            );
            """
        )

        if positions_exists and legs_exists:
            logger.success("✓ Positions tables created successfully!")

            # Show table structure
            positions_cols = await conn.fetch(
                """
                SELECT column_name, data_type 
                FROM information_schema.columns 
                WHERE table_name = 'positions'
                ORDER BY ordinal_position;
                """
            )

            logger.info("Positions table columns:")
            for col in positions_cols:
                logger.info(f"  - {col['column_name']}: {col['data_type']}")

            legs_cols = await conn.fetch(
                """
                SELECT column_name, data_type 
                FROM information_schema.columns 
                WHERE table_name = 'position_legs'
                ORDER BY ordinal_position;
                """
            )

            logger.info("Position_legs table columns:")
            for col in legs_cols:
                logger.info(f"  - {col['column_name']}: {col['data_type']}")
        else:
            logger.error("✗ Positions tables were not created!")
            if not positions_exists:
                logger.error("  - positions table missing")
            if not legs_exists:
                logger.error("  - position_legs table missing")

        await conn.close()

    except Exception as e:
        logger.error(f"Failed to verify new tables: {e}")
        raise


async def main():
    """Main function to clean and setup database."""
    # Get database credentials from environment or use defaults
    db_config = {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", 5432)),
        "database": os.getenv("DB_NAME", "trading_db"),
        "user": os.getenv("DB_USER", "postgres"),
        "password": os.getenv("DB_PASSWORD", "postgres"),
    }

    logger.info("=" * 60)
    logger.info("DATABASE RESET SCRIPT")
    logger.info("=" * 60)
    logger.warning("This will DELETE ALL DATA from the database!")

    # Confirm action
    response = input("\nAre you sure you want to continue? (yes/no): ")
    if response.lower() != "yes":
        logger.info("Operation cancelled by user")
        return

    try:
        # Step 1: Clean database
        logger.info("\n[1/4] Cleaning database...")
        await clean_database(**db_config)

        # Step 2: Verify clean
        logger.info("\n[2/4] Verifying database is clean...")
        await verify_clean(**db_config)

        # Step 3: Run migrations
        logger.info("\n[3/4] Running Alembic migrations...")
        run_alembic_upgrade()

        # Step 4: Verify new tables
        logger.info("\n[4/4] Verifying new tables...")
        await verify_new_tables(**db_config)

        logger.info("\n" + "=" * 60)
        logger.success("DATABASE RESET COMPLETED SUCCESSFULLY!")
        logger.info("=" * 60)

    except Exception as e:
        logger.error(f"\nDatabase reset failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
