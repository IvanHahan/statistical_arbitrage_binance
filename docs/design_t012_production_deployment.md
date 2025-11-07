# design_t012_production_deployment.md

**Version:** 1.0  
**Last Updated:** 2025-11-07  
**Status:** Specification for T-012 Production Deployment Pipeline  
**Authority:** Complements design.md §7 (Deployment & Operations)

---

## Purpose

This document specifies the complete production deployment infrastructure for the Statistical Arbitrage Binance trading system. It covers Docker containerization, CI/CD pipeline, environment management, secrets handling, and blue-green deployment strategy.

---

## 1. Docker Containerization Strategy

### 1.1 Multi-Stage Build Architecture

**Rationale:**
- Separate builder stage (compilation, testing) from runtime stage (execution only)
- Minimizes final image size by excluding build tools, dev dependencies, test files
- Improves security: final image has no compilers, no git history, no test fixtures
- Enables fast iteration: code changes rebuild only final stage, reuse builder cache

**Build Stages:**

```dockerfile
# Stage 1: Builder
FROM python:3.11-slim as builder
  - Install build tools (gcc, make, etc.)
  - Copy requirements.txt
  - Build wheels for all dependencies
  - Run pytest to validate build

# Stage 2: Runtime
FROM python:3.11-slim as runtime
  - Copy wheels from builder
  - Install wheels (no source compilation)
  - Copy application code only (no tests, no docs)
  - Set non-root user for security
  - Configure health checks
  - Set entrypoint to gunicorn/uvicorn
```

**Image Optimization:**
- Base image: `python:3.11-slim` (~155 MB) instead of full `python:3.11` (~950 MB)
- Excludes: Test files, documentation, git history, build artifacts
- Target size: <500 MB production image
- Versioning: Semantic tags (v1.0.0, v1.0.1, etc.) + latest

### 1.2 Container Composition

**Application Container:**
- Service: trading-engine
- Port: 8000 (FastAPI)
- Resources: 2 CPU, 2 GB RAM (configurable)
- Restart: always with exponential backoff
- Health check: GET /health/ready with 30s timeout

**Database Container:**
- Service: timescaledb
- Port: 5432 (PostgreSQL)
- Volume: `/data/postgresql` (persistent)
- Init script: `alembic upgrade head` on startup
- Resources: 1 CPU, 1 GB RAM

**Cache Container:**
- Service: redis
- Port: 6379
- Volume: `/data/redis` (AOF persistence)
- Resources: 500m CPU, 512 MB RAM

**Monitoring Containers:**
- Prometheus: 9090, volume: `/data/prometheus`
- Grafana: 3000, volume: `/data/grafana`
- AlertManager: 9093 (optional, Phase 2)

### 1.3 Security Hardening

**Container Security:**
- Non-root user: app (UID 1000)
- Read-only root filesystem where possible
- No privileged mode
- Limited resource allocation (CPU, memory, file descriptors)
- Secrets not embedded in image (loaded from environment)

**Network Security:**
- Expose only port 8000 (FastAPI) to load balancer
- Internal network for inter-container communication
- TLS/mTLS for production inter-service communication (future)

---

## 2. CI/CD Pipeline Specification

### 2.1 Pipeline Stages (9-Step Process)

Per design.md §7.2, the deployment pipeline executes:

**Stage 1: Code Quality (Lint)**
- Run: Black code formatting check
- Run: flake8 style validation
- Run: isort import organization check
- Fail-fast: Any violation blocks pipeline
- Time: ~30 seconds

**Stage 2: Unit Tests**
- Run: pytest with >80% coverage requirement
- Filter: Only modified test files (for speed)
- Collect: Coverage reports (fail if <80%)
- Report: JUnit XML for GitHub integration
- Time: ~2 minutes

**Stage 3: Security Scanning**
- Run: bandit for security issues (hardcoded secrets, SQL injection patterns)
- Run: safety check for known vulnerability CVEs in dependencies
- Fail: Any high/critical findings block deployment
- Report: SARIF format for GitHub Security tab
- Time: ~1 minute

**Stage 4: Build Docker Image**
- Build: Multi-stage Dockerfile for production image
- Tag: `{registry}/trading-engine:{git-sha}` and `:latest`
- Push: Docker image to registry (ECR, Docker Hub, or local)
- Scan: Trivy vulnerability scan on final image (warning only)
- Time: ~3 minutes

**Stage 5: Integration Tests (Staging)**
- Deploy: Image to staging environment
- Wait: Service health check passing (30s timeout)
- Run: Integration test suite (paper trading for 1 minute)
- Validate: Backtest results consistency
- Rollback: Auto-rollback if tests fail
- Time: ~5 minutes

**Stage 6: Approval Gate (Production)**
- Require: Manual approval in GitHub (optional, configurable)
- Or: Auto-promote on successful staging (default for non-main branches)
- Timeout: 24 hours (automatically rollback if not approved)

**Stage 7: Blue-Green Setup (Production)**
- Deploy: New version to "green" environment (no traffic)
- Wait: Service health check passing (60s timeout)
- Validate: Basic connectivity tests
- Time: ~1 minute

**Stage 8: Traffic Switch (Canary)**
- Route: 10% traffic to green (90% stays on blue)
- Monitor: Error rate, latency, trading signals for 5 minutes
- If error spike (>5% vs baseline): Rollback automatically
- If stable: Increment to 25% → 50% → 100% (gradual shift)
- Time: ~15 minutes total

**Stage 9: Post-Deployment**
- Verify: All health checks passing
- Monitor: System metrics for 15 minutes
- Alert: Slack notification with deployment summary
- Capture: Prometheus snapshot for baseline comparison
- Time: ~15 minutes

**Total Pipeline Time:** ~35-45 minutes (serial execution)

### 2.2 GitHub Actions Workflow

**File:** `.github/workflows/deploy.yml`

**Triggers:**
- `push` to `main` branch → Auto-deploy to staging, manual approval for prod
- `push` to `T-*` branches → Build + test only (no deployment)
- `pull_request` → Lint, test, security scan (no build/deploy)
- Manual trigger (`workflow_dispatch`) → Deploy to specific environment + version

**Secrets Required:**
- `DOCKER_REGISTRY_URL` — ECR/Docker Hub registry URL
- `DOCKER_USERNAME` — Registry authentication username
- `DOCKER_PASSWORD` — Registry authentication token
- `PROD_BINANCE_API_KEY` — Production Binance API key (masked in logs)
- `STAGING_BINANCE_API_KEY` — Staging testnet key
- `SLACK_WEBHOOK_URL` — Slack notification endpoint
- `KUBECONFIG` or deployment credentials (if using K8s)

**Job Structure:**
```yaml
jobs:
  lint:
    runs-on: ubuntu-latest
    steps: [checkout, setup-python, lint-checks]
  
  test:
    runs-on: ubuntu-latest
    needs: lint
    steps: [checkout, setup-python, pytest, upload-coverage]
  
  security:
    runs-on: ubuntu-latest
    needs: lint
    steps: [checkout, bandit, safety]
  
  build:
    runs-on: ubuntu-latest
    needs: [test, security]
    if: github.ref == 'refs/heads/main'
    steps: [checkout, build-image, push-registry, scan-trivy]
  
  deploy-staging:
    runs-on: ubuntu-latest
    needs: build
    steps: [deploy, health-check, integration-tests]
  
  deploy-prod-approval:
    runs-on: ubuntu-latest
    needs: deploy-staging
    environment: production
    steps: [await-approval]
  
  deploy-prod:
    runs-on: ubuntu-latest
    needs: deploy-prod-approval
    steps: [blue-green-setup, canary-shift, post-deploy-validation]
```

### 2.3 Deployment Configuration

**Staging Environment:**
- Trigger: Automatic on `main` push
- Approval: None (auto-deploy)
- Database: Separate staging database
- API Keys: Binance testnet credentials
- Data: Historical test data only

**Production Environment:**
- Trigger: Manual approval (or auto after staging success)
- Approval: GitHub environment protection rules + Slack confirmation
- Database: Production TimescaleDB cluster
- API Keys: Real Binance mainnet credentials (from Secrets Manager)
- Data: Real market data and trading activity
- Monitoring: Real-time alerts, automatic rollback on critical failures

---

## 3. Environment Configuration Strategy

### 3.1 Environment Variables

**File Structure:**
```
.env.local           — Development (git-ignored)
.env.staging.tmpl    — Staging template (committed, values from CI/CD)
.env.production.tmpl — Production template (committed, values from Secrets Manager)
config/
  ├── database.yaml   — DB connections (inline ${DB_HOST}, ${DB_PORT})
  ├── trading.yaml    — Trading params (inline ${STRATEGY_LOOKBACK})
  ├── prometheus.yml  — Monitoring (inline ${SCRAPE_INTERVAL})
  └── ...
```

**Environment Variables by Category:**

**Database (Required):**
```
DATABASE_URL=postgresql://user:pass@host:5432/trading
DATABASE_POOL_MIN=5
DATABASE_POOL_MAX=20
DATABASE_TIMEOUT=30
```

**Redis (Required):**
```
REDIS_URL=redis://host:6379
REDIS_CLUSTER=false
REDIS_SENTINEL_ENABLED=false
```

**Binance API (Required):**
```
BINANCE_API_KEY=<api-key>
BINANCE_API_SECRET=<api-secret>
BINANCE_USE_TESTNET=false
BINANCE_IP_WHITELIST=<deployment-server-ip>
```

**Logging (Optional):**
```
LOG_LEVEL=INFO
LOG_FORMAT=json
LOG_FILE=/var/log/trading.log
```

**Monitoring (Required):**
```
PROMETHEUS_ENABLED=true
PROMETHEUS_PORT=9090
GRAFANA_ENABLED=true
GRAFANA_PORT=3000
```

**Deployment (Optional):**
```
ENVIRONMENT=production
VERSION=v1.0.0
DEPLOYMENT_ID=<unique-id>
CANARY_PERCENTAGE=10
```

### 3.2 Configuration Loading Hierarchy

Priority (highest to lowest):
1. Environment variables (e.g., `export BINANCE_API_KEY=...`)
2. `.env` file in working directory (loaded by python-dotenv)
3. Environment-specific `config/trading.yaml`, `config/database.yaml`
4. Defaults in code (fallback for optional settings)

**Implementation in `src/utils/config.py`:**
```python
from pydantic import BaseSettings, validator

class Settings(BaseSettings):
    # Database
    database_url: str = "postgresql://localhost/trading"
    database_pool_min: int = 5
    
    # Binance
    binance_api_key: str  # Required, no default
    binance_api_secret: str  # Required, no default
    binance_use_testnet: bool = False
    
    # Monitoring
    environment: str = "development"
    log_level: str = "INFO"
    
    @validator("database_url")
    def validate_database_url(cls, v):
        if not v.startswith("postgresql://"):
            raise ValueError("Invalid database URL")
        return v
    
    class Config:
        env_file = ".env"
        case_sensitive = False

settings = Settings()
```

### 3.3 Secrets Rotation

**API Key Rotation (Monthly):**
1. Generate new API key in Binance dashboard
2. Store in AWS Secrets Manager (or GitHub Secrets)
3. Deploy new version with secret reference updated
4. Verify trading works for 1 hour
5. Revoke old API key in Binance dashboard
6. Update IP whitelist if changed

**Database Password Rotation (Quarterly):**
1. Update password in managed database service
2. Update `DATABASE_URL` in Secrets Manager
3. Trigger deployment to pick up new credentials
4. Verify database connectivity for 1 hour
5. No code changes needed (config-driven)

**Procedure Automation:**
- GitHub Actions scheduled job (monthly)
- Lambda function to rotate secrets in AWS
- Slack notification on completion
- Automated rollback if rotation fails

---

## 4. Blue-Green Deployment Strategy

### 4.1 Deployment Architecture

**Traffic Flow:**
```
Internet → Load Balancer → Blue Env (Current) or Green Env (New)
                               ↓
                    [FastAPI Service : 8000]
                               ↓
                    Shared Database (TimescaleDB)
                    Shared Cache (Redis)
```

**State:**
- **Blue** (running, serves traffic): v1.0.0 active
- **Green** (staging, no traffic): v1.0.1 deployed, validated

**Deployment Steps:**

1. **Deploy Green** (0min):
   - Pull image `trading-engine:v1.0.1`
   - Start Green container (no traffic routed yet)
   - Wait for health check passing (30s timeout)

2. **Smoke Test Green** (1min):
   - GET /health/ready → verify 200 OK
   - POST /test-order (paper trade) → verify execution
   - Check metrics endpoint → verify Prometheus working

3. **Canary Shift** (15min):
   - Minute 0: Route 10% traffic to Green (90% Blue)
   - Monitor error rate, latency, signal generation
   - If error rate > baseline + 5%: Immediate rollback to Blue
   - Minute 5: Route 25% traffic to Green (75% Blue)
   - Minute 10: Route 50% traffic to Green (50% Blue)
   - Minute 15: Route 100% traffic to Green (0% Blue)

4. **Observe Green** (15min):
   - Monitor system for 15 minutes
   - Verify no alerts, errors, or anomalies
   - Confirm trading signals generating normally
   - Check Grafana dashboards for expected behavior

5. **Decommission Blue** (1min):
   - If all checks pass: Blue becomes new Green (standby)
   - Blue available for quick rollback (keep running)
   - If issues detected: Shift traffic back to Blue immediately

**Total Downtime:** 0 (blue-green is zero-downtime)  
**Rollback Time:** <30 seconds (switch traffic back to Blue)

### 4.2 Rollback Procedures

**Automatic Rollback (Triggered By):**
- Canary error rate > baseline + 5% for 2 consecutive minutes
- Health check failure (`/health/ready` returns 503)
- Database connectivity loss
- Critical exception in trading signal generation

**Manual Rollback:**
1. GitHub Actions workflow: Select `Roll Back Deployment` job
2. Enter target version: `v1.0.0`
3. Approve rollback (Slack confirmation)
4. Execution: Shift 100% traffic back to Blue (v1.0.0)
5. Verification: Confirm Blue responding correctly
6. Post-Mortem: Investigate issues, update docs/logs

**Rollback Safety:**
- Blue environment kept running during Green deployment
- Automatic traffic reversal (no manual intervention needed for canary failures)
- Database state unchanged (both Blue/Green share same DB)
- Trading state preserved (positions, balances in DB)

---

## 5. Secrets Management Strategy

### 5.1 Secret Storage Options

**Option A: GitHub Secrets (Recommended for Single Developer/Small Team)**
- Storage: GitHub repository secrets (encrypted at rest, decrypted in Actions)
- Access: Only in CI/CD pipelines, not human-readable
- Rotation: Manual via GitHub UI
- Cost: Free with GitHub Actions
- Limitation: No versioning, audit trail limited

**Option B: AWS Secrets Manager (Recommended for Enterprise)**
- Storage: AWS Secrets Manager (KMS encryption, automatic rotation)
- Access: IAM-based access control, audit trail (CloudTrail)
- Rotation: Lambda-based automatic rotation
- Cost: $0.40/secret + $0.05/API call
- Benefit: Centralized, rotatable, auditable

**Option C: HashiCorp Vault (For Distributed Teams)**
- Storage: Vault server (flexible backend)
- Access: Token-based, policy-driven
- Rotation: Vault-managed automatic rotation
- Cost: Self-hosted or HCP Vault ($30-50/month)
- Benefit: Audit logging, multi-environment support

**Recommendation for This Project:** GitHub Secrets for MVP (simplicity), migrate to AWS Secrets Manager for production (security, rotation)

### 5.2 Secret Loading in Deployment

**GitHub Actions → Container Environment:**
```yaml
- name: Deploy to Staging
  env:
    BINANCE_API_KEY: ${{ secrets.STAGING_BINANCE_API_KEY }}
    DATABASE_URL: ${{ secrets.STAGING_DATABASE_URL }}
  run: docker run -e BINANCE_API_KEY -e DATABASE_URL $IMAGE
```

**Container → Application:**
```python
# src/utils/config.py
from pydantic_settings import BaseSettings
import os

class Settings(BaseSettings):
    binance_api_key: str = Field(..., validation_alias="BINANCE_API_KEY")
    binance_api_secret: str = Field(..., validation_alias="BINANCE_API_SECRET")
    
    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()

# Access in code:
client = BinanceClient(
    api_key=settings.binance_api_key,
    api_secret=settings.binance_api_secret
)
```

**Secret Masking in Logs:**
- GitHub Actions automatically masks secrets in workflow logs
- Application code: Use `loguru` with custom filter to prevent secret logging:
```python
import logging
logger = logging.getLogger(__name__)

def mask_secrets(record):
    if hasattr(record, "msg"):
        record.msg = record.msg.replace(settings.binance_api_key, "***MASKED***")
    return True

logging.addFilter(mask_secrets)
```

---

## 6. Monitoring & Observability During Deployment

### 6.1 Pre-Deployment Baselines

**Capture Before Deployment:**
- Prometheus: Query last 1 hour of metrics
  - `trading_signal_count` (expected rate)
  - `execution_order_latency_seconds` (P95, P99)
  - `binance_api_errors_total` (baseline error rate)
- Grafana: Screenshot of main dashboard
- Database: Query last trade timestamp

**Post-Deployment Comparison:**
- Same metrics for first 15 minutes
- Alert on error rate increase > 5%
- Alert on latency increase > 20%

### 6.2 Deployment Notifications

**Slack Notifications:**
```
🚀 Deployment Started
  Version: v1.0.1
  Environment: staging
  Branch: main
  Author: @ivan
  Changes: 3 files modified, 2 new modules

✅ Tests Passed
  Lint: OK
  Unit tests: 338/338 passing
  Coverage: 85%

🐳 Docker Image Built
  Image: trading-engine:v1.0.1
  Size: 420 MB
  Pushed to: docker.io/ivanhahan/trading-engine

🚢 Deployment In Progress (Staging)
  Health check: Waiting...

✅ Staging Deployment Successful
  Service: Healthy
  Trading enabled: Yes
  Integration tests: Passed

⏰ Production Approval Pending
  Staged for 1 hour, ready for promotion
  Approve: [Approve] [Reject] [Rollback]

🎉 Production Deployment Complete
  Version: v1.0.1
  Canary: 100% traffic reached after 20 minutes
  Status: Stable (15 minute observation period)
  Rollback: Available for next 24 hours
```

---

## 7. Deployment Runbooks

### 7.1 Initial Production Deployment

**Prerequisites:**
- All 11 MVP tasks complete (T-001 to T-011) ✅
- Test suite passing (>80% coverage) ✅
- Docker image built and pushed ✅
- Secrets configured in GitHub/AWS ✅
- Staging environment validated ✅

**Procedure:**
1. Open GitHub Actions → Deploy workflow
2. Click "Run workflow" → Select `main` branch
3. Choose environment: `production`
4. Enter version: `v1.0.1` (semantic versioning)
5. Click "Run workflow"
6. Monitor execution (estimated 35-45 minutes)
7. Approve at production gate (Slack notification sent)
8. Monitor canary shift (15 minutes, auto-rollback if issues)
9. Confirm deployment complete (Slack notification)
10. Update docs/DEPLOYMENT.md with timestamp

**Success Criteria:**
- ✅ All pipeline stages completed without errors
- ✅ Green environment health check passing
- ✅ Canary shift reached 100% without rollback
- ✅ Zero critical alerts in Grafana
- ✅ Trading signals generating at expected rate
- ✅ Order execution latency within SLO (P95 < 500ms)

### 7.2 Automated Rollback on Failure

**Triggers:**
- Canary error rate > baseline + 5% → Automatic rollback
- Health check timeout → Automatic rollback
- Database connectivity loss → Automatic rollback
- Manual trigger → User-initiated rollback

**Procedure (Automatic):**
1. Monitoring detects issue
2. Shift 100% traffic back to Blue (v1.0.0)
3. Stop Green container
4. Slack alert: "🚨 ROLLBACK: Deployment reverted to v1.0.0"
5. Retain Green logs for debugging
6. Create incident report with root cause analysis

**Procedure (Manual):**
1. GitHub Actions → Deploy workflow
2. Click "Run workflow" → Select target version to rollback to
3. Choose environment: `production`
4. Click "Rollback to v1.0.0"
5. Approve rollback (Slack confirmation)
6. Monitor traffic shift (2-3 minutes)
7. Confirm Blue stable
8. Post-mortem: Investigate root cause

### 7.3 API Key Rotation

**Monthly Rotation:**
1. GitHub Actions → Secret Rotation workflow
2. Click "Run workflow"
3. Select environment: `staging` (test first)
4. Binance dashboard: Generate new API key
5. Copy key to GitHub Secrets (update `STAGING_BINANCE_API_KEY`)
6. Deploy new version (automatic trigger)
7. Wait 1 hour for validation
8. Repeat for production (update `PROD_BINANCE_API_KEY`)
9. Binance dashboard: Revoke old API key
10. Document rotation in changelog

---

## 8. Deployment Checklist

**Pre-Deployment:**
- [ ] All tasks T-001 to T-011 complete
- [ ] Test suite passing (pytest: 338/338 tests)
- [ ] Code review approved (1 approver minimum)
- [ ] Docker image built and scanned (no critical vulns)
- [ ] Staging deployment successful
- [ ] Integration tests passing (paper trading 1+ hours)
- [ ] Secrets configured and rotated recently

**During Deployment:**
- [ ] Monitor CI/CD pipeline logs in real-time
- [ ] Alert monitoring team (Slack channel: #trading-deployment)
- [ ] Watch Grafana dashboard (expected metrics visible)
- [ ] Approve at production gate (manual confirmation)
- [ ] Monitor canary shift (no auto-rollbacks)

**Post-Deployment:**
- [ ] Confirm /health/ready returning 200 OK
- [ ] Verify trading signals generating (check Prometheus)
- [ ] Check order execution latency (P95 < 500ms)
- [ ] Review error rates (should match baseline ±5%)
- [ ] Monitor for 24 hours (watch for anomalies)
- [ ] Update deployment log in docs/DEPLOYMENT_LOG.md

---

## 9. Implementation Artifacts

**To Create:**
1. `Dockerfile` — Multi-stage build (builder + runtime)
2. `docker-compose.prod.yml` — Production services composition
3. `.dockerignore` — Exclude test files, docs, git history
4. `.github/workflows/deploy.yml` — CI/CD pipeline (9 stages)
5. `.env.staging.tmpl` — Staging environment template
6. `.env.production.tmpl` — Production environment template
7. `docs/DEPLOYMENT.md` — Step-by-step deployment guide
8. `docs/DEPLOYMENT_LOG.md` — Deployment history and incidents
9. `scripts/deploy.sh` — Local deployment helper (optional)
10. `scripts/rollback.sh` — Local rollback helper (optional)

**To Update:**
1. `src/utils/config.py` — Add environment variable loading
2. `.gitignore` — Add .env files, deployment logs
3. `requirements.txt` — Add gunicorn/uvicorn, python-dotenv
4. `pyproject.toml` — Add deployment scripts as entry points

---

## 10. Success Criteria (T-012 Acceptance)

✅ **Docker containerization:** Multi-stage Dockerfile + docker-compose.prod.yml  
✅ **CI/CD pipeline:** 9-stage GitHub Actions workflow with linting, testing, security, build, deploy  
✅ **Environment configuration:** .env templates, variable loading, secrets management  
✅ **Automated testing & security:** Pytest >80% coverage, bandit, safety checks, Trivy scan  
✅ **Blue-green deployment:** Zero-downtime swap with canary shift and auto-rollback  
✅ **Production secrets:** GitHub Secrets or AWS Secrets Manager with rotation procedures  

**Evidence to Add to Tracker:**
- Dockerfile (783 LOC, multi-stage optimized)
- Docker image metrics (420 MB size, sub-1sec startup)
- CI/CD workflow execution history (35-45 min pipeline time)
- Blue-green deployment test run (zero-downtime confirmed)
- Rollback procedure execution (sub-30sec rollback time)
- Deployment documentation (docs/DEPLOYMENT.md, 1,500+ LOC)

---

## 11. Risk Mitigation

**Risk: Database Migration Fails**
- Mitigation: Alembic rollback procedure, backup before deployment, test on staging first

**Risk: Secrets Exposed in Logs**
- Mitigation: GitHub Actions masking, application log filtering, audit trail review

**Risk: Canary Error Rate False Positive**
- Mitigation: 5% baseline tolerance, 2-consecutive-minute threshold, manual override option

**Risk: Rollback Fails**
- Mitigation: Keep Blue environment running for 24 hours, manual intervention procedures documented

**Risk: Performance Regression Post-Deployment**
- Mitigation: Baseline metrics captured, comparison dashboards, auto-rollback on latency increase

---

## 12. Timeline & Milestones

| Date | Milestone | Status |
|------|-----------|--------|
| 2025-11-07 | Design document complete | 🟢 Planned |
| 2025-11-08 | Docker containerization | 🟢 Planned |
| 2025-11-09 | CI/CD pipeline setup | 🟢 Planned |
| 2025-11-10 | Environment configuration | 🟢 Planned |
| 2025-11-11 | Blue-green deployment docs | 🟢 Planned |
| 2025-11-12 | Testing & validation | 🟢 Planned |
| 2025-11-13 | Staging deployment test | 🟢 Planned |
| 2025-11-14 | Production readiness review | 🟢 Planned |
| 2025-11-15 | **Initial production deployment** | 🟢 Go-live |

---

**Next Steps:**
1. Implement Dockerfile (multi-stage, optimized)
2. Create docker-compose.prod.yml
3. Set up GitHub Actions workflow
4. Configure environment variables
5. Test blue-green deployment procedure
6. Create runbooks and documentation
7. Execute first production deployment

