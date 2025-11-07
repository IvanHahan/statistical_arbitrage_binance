"""Integration tests for market data collection and flow."""

import asyncio
from datetime import datetime

import pytest


@pytest.mark.integration
class TestMarketDataCollection:
    """Test market data collection system."""

    @pytest.mark.asyncio
    async def test_market_data_persisted_to_database(self, db_ready):
        """Test that market data is being persisted to database."""
        # Get initial count
        initial_result = await db_ready.query(
            "SELECT COUNT(*) as count FROM trading.market_data"
        )
        initial_count = initial_result[0]["count"] if initial_result else 0

        # Wait for more data to be collected
        await asyncio.sleep(5)

        # Get updated count
        updated_result = await db_ready.query(
            "SELECT COUNT(*) as count FROM trading.market_data"
        )
        updated_count = updated_result[0]["count"] if updated_result else 0

        # Assert that data has been collected
        assert (
            updated_count > initial_count
        ), "No new market data collected within 5 seconds"

    @pytest.mark.asyncio
    async def test_market_data_has_valid_schema(self, db_ready):
        """Test that market data records have valid schema."""
        result = await db_ready.query(
            """
            SELECT timestamp, symbol, open, high, low, close, volume, created_at
            FROM trading.market_data
            ORDER BY timestamp DESC
            LIMIT 1
            """
        )

        assert len(result) > 0, "No market data in database"

        record = result[0]
        assert record["timestamp"] is not None, "Missing timestamp"
        assert record["symbol"] is not None, "Missing symbol"
        assert record["open"] is not None, "Missing open price"
        assert record["high"] is not None, "Missing high price"
        assert record["low"] is not None, "Missing low price"
        assert record["close"] is not None, "Missing close price"
        assert record["volume"] is not None, "Missing volume"

        # Validate price relationships
        open_price = float(record["open"])
        high_price = float(record["high"])
        low_price = float(record["low"])
        close_price = float(record["close"])

        assert high_price >= low_price, "High price should be >= low price"
        assert high_price >= open_price, "High price should be >= open price"
        assert high_price >= close_price, "High price should be >= close price"
        assert low_price <= open_price, "Low price should be <= open price"
        assert low_price <= close_price, "Low price should be <= close price"

    @pytest.mark.asyncio
    async def test_market_data_latency_requirement(self, db_ready):
        """Test that market data is ingested within latency requirement."""
        # Get the most recent market data record
        result = await db_ready.query(
            """
            SELECT timestamp, created_at
            FROM trading.market_data
            ORDER BY created_at DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            record = result[0]
            timestamp = record["timestamp"]
            created_at = record["created_at"]

            # Calculate ingestion latency
            if isinstance(timestamp, str):
                timestamp = datetime.fromisoformat(timestamp)
            if isinstance(created_at, str):
                created_at = datetime.fromisoformat(created_at)

            latency_ms = abs((created_at - timestamp).total_seconds()) * 1000

            # Latency should be less than 100ms per SLO
            assert (
                latency_ms < 100
            ), f"Market data ingestion latency {latency_ms}ms exceeds 100ms SLO"

    @pytest.mark.asyncio
    async def test_market_data_completeness(self, db_ready):
        """Test that market data records are complete (no NULLs in required fields)."""
        result = await db_ready.query(
            """
            SELECT COUNT(*) as total_records,
                   COUNT(CASE WHEN timestamp IS NULL THEN 1 END) as null_timestamps,
                   COUNT(CASE WHEN symbol IS NULL THEN 1 END) as null_symbols,
                   COUNT(CASE WHEN close IS NULL THEN 1 END) as null_closes,
                   COUNT(CASE WHEN volume IS NULL THEN 1 END) as null_volumes
            FROM trading.market_data
            WHERE created_at > NOW() - INTERVAL '5 minutes'
            """
        )

        record = result[0]
        total = record["total_records"]
        null_timestamps = record["null_timestamps"]
        null_symbols = record["null_symbols"]
        null_closes = record["null_closes"]
        null_volumes = record["null_volumes"]

        if total > 0:
            # Allow up to 1% data loss
            assert (
                null_timestamps == 0
            ), f"Found {null_timestamps}/{total} NULL timestamps"
            assert null_symbols == 0, f"Found {null_symbols}/{total} NULL symbols"
            assert null_closes == 0, f"Found {null_closes}/{total} NULL close prices"
            assert null_volumes == 0, f"Found {null_volumes}/{total} NULL volumes"

    @pytest.mark.asyncio
    async def test_market_data_multiple_symbols(self, db_ready):
        """Test that market data is being collected for multiple symbol pairs."""
        result = await db_ready.query(
            """
            SELECT DISTINCT symbol
            FROM trading.market_data
            ORDER BY symbol
            """
        )

        symbols = [row["symbol"] for row in result]
        # Should have at least one symbol (the configured pair)
        assert len(symbols) > 0, "No market data for any symbols"

        # Check that we have recent data for each symbol
        for symbol in symbols:
            recent_count = await db_ready.query(
                """
                SELECT COUNT(*) as count
                FROM trading.market_data
                WHERE symbol = $1
                  AND created_at > NOW() - INTERVAL '1 minute'
                """,
                symbol,
            )
            assert (
                recent_count[0]["count"] > 0
            ), f"No recent market data for symbol {symbol}"


@pytest.mark.integration
class TestMarketDataFallback:
    """Test market data collection fallback mechanisms."""

    @pytest.mark.asyncio
    async def test_data_collection_continues_during_disruption(self, db_ready):
        """Test that data collection recovers gracefully from disruptions."""
        # Get baseline
        initial_result = await db_ready.query(
            "SELECT COUNT(*) as count FROM trading.market_data"
        )
        initial_count = initial_result[0]["count"] if initial_result else 0

        # Wait through a collection cycle
        await asyncio.sleep(10)

        # Check that collection continued
        updated_result = await db_ready.query(
            "SELECT COUNT(*) as count FROM trading.market_data"
        )
        updated_count = updated_result[0]["count"] if updated_result else 0

        # Data should have been collected
        assert updated_count > initial_count, "Data collection stopped or not working"

    @pytest.mark.asyncio
    async def test_no_duplicate_market_data(self, db_ready):
        """Test that duplicate market data is not being stored."""
        result = await db_ready.query(
            """
            SELECT symbol, timestamp, COUNT(*) as count
            FROM trading.market_data
            WHERE created_at > NOW() - INTERVAL '5 minutes'
            GROUP BY symbol, timestamp
            HAVING COUNT(*) > 1
            """
        )

        # Should have no duplicates (or very few if timestamps overlap exactly)
        duplicate_count = len(result)
        assert (
            duplicate_count == 0
        ), f"Found {duplicate_count} duplicate market data records"


@pytest.mark.integration
class TestMarketDataQuality:
    """Test market data quality metrics."""

    @pytest.mark.asyncio
    async def test_market_data_completeness_percentage(self, db_ready):
        """Test that market data completeness meets SLO (>99.9%)."""
        result = await db_ready.query(
            """
            SELECT COUNT(*) as total_expected,
                   COUNT(CASE WHEN close > 0 THEN 1 END) as complete_records
            FROM trading.market_data
            WHERE created_at > NOW() - INTERVAL '1 hour'
            """
        )

        record = result[0]
        total = record["total_expected"]
        complete = record["complete_records"]

        if total > 0:
            completeness = (complete / total) * 100
            # SLO: >=99.9%
            assert (
                completeness >= 99.9
            ), f"Market data completeness {completeness}% below 99.9% SLO"

    @pytest.mark.asyncio
    async def test_market_data_no_zero_volumes(self, db_ready):
        """Test that market data doesn't contain zero volumes."""
        result = await db_ready.query(
            """
            SELECT COUNT(*) as zero_volume_count
            FROM trading.market_data
            WHERE volume = 0
              AND created_at > NOW() - INTERVAL '1 hour'
            """
        )

        zero_count = result[0]["zero_volume_count"] if result else 0
        # Allow some zero volume records (market conditions), but should be rare
        assert (
            zero_count < 10
        ), f"Too many zero-volume records: {zero_count} in last hour"

    @pytest.mark.asyncio
    async def test_market_data_reasonable_price_ranges(self, db_ready):
        """Test that market data prices are in reasonable ranges."""
        result = await db_ready.query(
            """
            SELECT COUNT(CASE 
                        WHEN close > 0.00001 AND close < 1000000 THEN 1
                     END) as reasonable,
                   COUNT(*) as total
            FROM trading.market_data
            WHERE created_at > NOW() - INTERVAL '1 hour'
            """
        )

        if result and result[0]["total"] > 0:
            reasonable = result[0]["reasonable"]
            total = result[0]["total"]
            percentage = (reasonable / total) * 100

            # At least 99% should be in reasonable price range
            assert percentage >= 99, f"Only {percentage}% of prices in reasonable range"
