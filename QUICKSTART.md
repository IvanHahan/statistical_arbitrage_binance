# Quick Start Guide - Statistical Arbitrage Binance

## Prerequisites

- Docker & Docker Compose installed
- Git repository configured
- `.env` file with API credentials (already configured)

## Starting the Application

### 1. Start All Services (Recommended)

```bash
# Start all services (app, database, redis, prometheus, grafana)
docker-compose up -d

# View logs
docker-compose logs -f app

# Stop all services
docker-compose down
```

### 2. Check Service Status

```bash
# Check if all services are running
docker-compose ps

# View specific service logs
docker-compose logs -f app        # FastAPI app
docker-compose logs -f timescaledb # Database
docker-compose logs -f redis       # Redis
```

## Accessing Services

### FastAPI Application
- **API**: http://localhost:8000
- **Swagger UI Docs**: http://localhost:8000/docs
- **ReDoc**: http://localhost:8000/redoc
- **Health Check**: http://localhost:8000/health
- **Database Health**: http://localhost:8000/health/db
- **Collector Health**: http://localhost:8000/health/collector

### Database (TimescaleDB)
- **Host**: localhost
- **Port**: 5432
- **Database**: trading_db
- **User**: postgres
- **Password**: postgres

### Redis
- **Host**: localhost
- **Port**: 6379
- **DB**: 0 (default)

### Monitoring
- **Prometheus**: http://localhost:9090
- **Grafana**: http://localhost:3000
  - Default credentials: admin/admin

## Development vs Production

### Development (Local)
```bash
pip install -r requirements.txt
export $(cat .env | xargs)
uvicorn src.main:app --reload --host 0.0.0.0 --port 8000
```

### Docker Production
```bash
docker-compose up -d
```

## Rebuilding Docker Images

If you make code changes:

```bash
# Rebuild the app image
docker-compose build app

# Restart with new image
docker-compose up -d app
```

## Running Tests

```bash
# Run all tests
docker-compose exec app pytest

# Run with coverage
docker-compose exec app pytest --cov=src

# Run specific test file
docker-compose exec app pytest tests/test_market_data_collector.py -v
```

## Database Migrations

```bash
# Run Alembic migrations
docker-compose exec app alembic upgrade head

# Create new migration
docker-compose exec app alembic revision --autogenerate -m "Migration description"
```

## Troubleshooting

### Port Already in Use
```bash
# Find and kill process on port 8000
lsof -i :8000
kill -9 <PID>

# Or use different port in docker-compose.yml
# Change "8000:8000" to "8001:8000" for example
```

### Database Connection Issues
```bash
# Check if database is ready
docker-compose logs timescaledb | grep "ready to accept"

# Wait for database to be ready
docker-compose exec timescaledb pg_isready -h localhost -U postgres
```

### Redis Connection Issues
```bash
# Test Redis connection
docker-compose exec redis redis-cli ping

# Should respond: PONG
```

## Cleanup

```bash
# Stop and remove all containers
docker-compose down

# Stop, remove containers, and delete volumes
docker-compose down -v

# Remove all images
docker-compose down --rmi all
```

## Next Steps

1. Access the API documentation at http://localhost:8000/docs
2. Monitor the application health at http://localhost:8000/health/collector
3. View metrics in Grafana at http://localhost:3000
4. Check database at http://localhost:5432

For detailed API usage, see the Swagger UI documentation.
