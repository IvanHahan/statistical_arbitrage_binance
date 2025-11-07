# DEPLOYMENT.md - Production Deployment Runbook

**Version:** 1.0  
**Last Updated:** 2025-11-07  
**Author:** Ivan Hahanov  
**Audience:** DevOps, SREs, Release Engineers

---

## Table of Contents

1. [Prerequisites](#prerequisites)
2. [Initial Production Deployment](#initial-production-deployment)
3. [Routine Update Deployment](#routine-update-deployment)
4. [Blue-Green Deployment Procedure](#blue-green-deployment-procedure)
5. [Canary Traffic Shift](#canary-traffic-shift)
6. [Rollback Procedures](#rollback-procedures)
7. [Secrets Rotation](#secrets-rotation)
8. [Monitoring & Validation](#monitoring--validation)
9. [Incident Response](#incident-response)
10. [Troubleshooting](#troubleshooting)

---

## Prerequisites

### Required Access & Permissions

- [ ] GitHub repository write access (`statistical_arbitrage_binance`)
- [ ] GitHub Secrets access (organization or repository level)
- [ ] Docker registry login (docker.io or ECR)
- [ ] AWS access (if using AWS Secrets Manager)
- [ ] Binance API dashboard access (for IP whitelisting, key rotation)
- [ ] Slack workspace access (for deployment notifications)
- [ ] Server/VM SSH access (if on-premises deployment)

### Pre-Deployment Checklist

- [ ] All tasks T-001 to T-011 verified complete
- [ ] Test suite passing: `pytest tests/ -v` → all tests passing, coverage ≥80%
- [ ] Code review approved (minimum 1 approver)
- [ ] No high/critical security findings from bandit/safety
- [ ] Staging environment tested and validated
- [ ] Database backups current (RDS automated backups enabled)
- [ ] Monitoring alerts configured (Grafana dashboards, Slack channels)
- [ ] Incident response team notified and available
- [ ] Deployment window scheduled (off-peak hours if possible)
- [ ] Rollback procedure tested and ready

### Required Secrets in GitHub

```
DOCKER_REGISTRY_URL         = docker.io
DOCKER_USERNAME             = <username>
DOCKER_PASSWORD             = <token>
STAGING_BINANCE_API_KEY     = <testnet key>
STAGING_BINANCE_API_SECRET  = <testnet secret>
STAGING_DATABASE_PASSWORD   = <staging db pass>
PROD_BINANCE_API_KEY        = <mainnet key>
PROD_BINANCE_API_SECRET     = <mainnet secret>
PROD_DATABASE_PASSWORD      = <production db pass>
PROD_GRAFANA_PASSWORD       = <grafana pass>
SLACK_WEBHOOK_URL           = https://hooks.slack.com/services/...
```

---

## Initial Production Deployment

**Estimated Time:** 45-60 minutes  
**Downtime:** 0 minutes (blue-green deployment)

### Step 1: Prepare Release

```bash
# On your development machine
git checkout main
git pull origin main

# Verify all tests pass locally
pytest tests/ -v --cov=src

# Create git tag for release
git tag -a v1.0.0 -m "Release v1.0.0 - Initial production deployment"
git push origin v1.0.0
```

### Step 2: Trigger Deployment Workflow

1. **Navigate to GitHub Actions:**
   - Open: https://github.com/IvanHahan/statistical_arbitrage_binance/actions
   - Select workflow: "Deploy Trading System"

2. **Run Workflow:**
   - Click "Run workflow"
   - Branch: `main`
   - (Leave inputs empty for automatic deployment)
   - Click "Run workflow"

3. **Monitor Pipeline:**
   - Watch stages execute in sequence:
     - ✓ Lint (30 sec)
     - ✓ Test (2 min)
     - ✓ Security (1 min)
     - ✓ Build (3 min)
     - ✓ Deploy Staging (5 min)
     - ⏸ Production Approval (manual)
     - ✓ Blue-Green Setup (1 min)
     - ✓ Canary Shift (15 min)
     - ✓ Post-Deployment (15 min)

### Step 3: Approve Production Deployment

1. **At "Production Approval Gate" stage:**
   - GitHub shows environment protection rules requiring approval
   - Slack sends message: "⏰ Production Approval Pending"
   - Click link or use GitHub UI to review and approve

2. **Approval Checklist:**
   - [ ] Staging deployment succeeded
   - [ ] All tests passed (coverage ≥80%)
   - [ ] No security vulnerabilities found
   - [ ] Docker image scanned (Trivy)
   - [ ] Incident response team ready
   - [ ] Approval from release manager

### Step 4: Monitor Blue-Green Deployment

**Timeline:**
```
00:00 - Green environment deployed (no traffic)
00:30 - Green health checks passing
01:00 - Canary shift starts (10% traffic → Green)
06:00 - 25% traffic → Green
11:00 - 50% traffic → Green
16:00 - 100% traffic → Green (Blue now standby)
31:00 - 15-minute observation complete
32:00 - Deployment finished, Blue available for rollback
```

**During Canary Shift, Monitor:**
- Slack notifications for each traffic increment
- Grafana dashboard: error rate, latency, signal generation
- Prometheus `/metrics` endpoint for baseline comparison
- Application logs: no exceptions or warnings

### Step 5: Post-Deployment Validation

```bash
# Verify production health (within 5 minutes of deployment)
curl -v http://PROD_SERVER:8000/health/ready

# Check trading signals generating
curl http://PROD_SERVER:9090/api/v1/query?query=trading_signal_count

# Verify database connectivity
psql -h PROD_DB_HOST -U trading -c "SELECT version();"

# Check Redis connectivity
redis-cli -h PROD_CACHE_HOST ping
```

### Step 6: Update Documentation

```bash
# Log deployment
echo "$(date '+%Y-%m-%d %H:%M:%S') - v1.0.0 deployed to production (SUCCESS)" >> docs/DEPLOYMENT_LOG.md

# Commit changes
git add docs/DEPLOYMENT_LOG.md
git commit -m "Log: v1.0.0 production deployment"
git push origin main
```

---

## Routine Update Deployment

**For regular updates after initial deployment**

### Step 1: Prepare Code Changes

```bash
# Create feature branch
git checkout -b T-014-feature-name

# Make code changes, test locally
pytest tests/ -v

# Commit and push
git add .
git commit -m "T-014: Feature description"
git push origin T-014-feature-name
```

### Step 2: Create Pull Request

1. **GitHub PR:**
   - Target: `main`
   - Title: `T-014: Feature description`
   - Description: Link to task, acceptance criteria, testing notes

2. **GitHub Actions Automatic Checks:**
   - Lint: ✓ (runs automatically)
   - Test: ✓ (runs automatically)
   - Security: ✓ (runs automatically)
   - *Build & Deploy: Skipped (PR branch, not main)*

3. **Code Review:**
   - Minimum 1 approval required
   - Reviewer checks: design, tests, security
   - CI/CD status must be passing (green checkmarks)

### Step 3: Merge to Main

1. **Merge PR:**
   - Click "Squash and merge" (recommended for clean history)
   - Delete branch after merge
   - GitHub automatically closes PR

2. **Automatic Deployment Triggers:**
   - GitHub Actions detects push to `main`
   - Build stage starts (8-10 minutes)
   - Staging deployment starts automatically
   - Slack: "✅ Staging Deployment Successful"
   - Slack: "⏰ Production Approval Pending"

### Step 4: Approve & Monitor Production

1. **Approval Gate (same as initial deployment):**
   - Review staging test results
   - Approve in GitHub environment protection
   - Slack: Approval accepted, canary shift starts

2. **Monitor Canary (same as initial deployment):**
   - Track traffic shift percentages (10% → 25% → 50% → 100%)
   - Watch error rates and latency
   - Auto-rollback triggers if issues detected

---

## Blue-Green Deployment Procedure

### Architecture Overview

```
┌─────────────────────────────────────────┐
│         Load Balancer (Nginx)           │
│    Routes traffic based on config       │
└──┬──────────────────┬───────────────────┘
   │                  │
   v                  v
┌─────────────────┐  ┌─────────────────┐
│  BLUE (Active)  │  │ GREEN (Standby) │
│  v1.0.0         │  │ v1.0.1          │
│  100% traffic   │  │ 0% traffic      │
└─────────────────┘  └─────────────────┘
   │                  │
   └──┬──────────────┬┘
      v              v
   ┌──────────────────────┐
   │  Shared Database     │
   │  Shared Redis Cache  │
   └──────────────────────┘
```

### Step-by-Step Procedure

**Step 1: Deploy Green**

```bash
# SSH to production server
ssh deploy@PROD_SERVER

# Load environment variables
source .env.production

# Pull new image
docker pull ${DOCKER_REGISTRY}/trading-engine:${APP_VERSION_NEW}

# Start Green environment (no traffic yet)
docker-compose -f docker-compose.prod.yml \
  --profile green \
  up -d trading-engine-green

# Expected output:
# Creating trading-engine-green ... done
```

**Step 2: Smoke Test Green**

```bash
# Test Green health check
curl http://localhost:8001/health/ready
# Expected: 200 OK with {"status":"ready"}

# Test Green metrics endpoint
curl http://localhost:8001/metrics | head -20
# Expected: Prometheus metrics available

# Check Green logs
docker logs trading-engine-green | tail -50
# Expected: No errors, "INFO Application startup complete"
```

**Step 3: Update Load Balancer Config**

```bash
# Edit Nginx configuration
nano /etc/nginx/conf.d/trading.conf

# Change upstream blue_env to include both blue and green:
# upstream trading_backend {
#     least_conn;
#     server trading-engine-blue:8000 weight=90;  # 90% traffic (Blue)
#     server trading-engine-green:8000 weight=10; # 10% traffic (Green)
# }

# Test Nginx config
nginx -t
# Expected: "syntax is ok, test is successful"

# Reload Nginx (zero-downtime)
systemctl reload nginx
```

**Step 4: Monitor Error Rate**

```bash
# Query Prometheus for error rate
curl -s 'http://localhost:9090/api/v1/query?query=rate(binance_api_errors_total[5m])' | jq .

# Check Grafana dashboard
# Navigate to: http://localhost:3000/d/trading-system
# Watch panels: API Error Rate, Order Latency, Signal Generation

# Expected: Error rate ≤ baseline + 5%
```

---

## Canary Traffic Shift

### Progressive Traffic Migration

```
Time    Blue   Green   Notes
─────────────────────────────────────────────
00:00   100%   0%      Green deployed, smoke tested
05:00   90%    10%     Canary: 10% traffic shift
05:05   ✓      ✓       Monitor error rate
10:00   75%    25%     Canary: 25% traffic shift
10:05   ✓      ✓       Monitor error rate
15:00   50%    50%     Canary: 50% traffic shift (50-50 split)
15:05   ✓      ✓       Monitor error rate
20:00   0%     100%    Canary: 100% traffic shift
20:05   ✓      ✓       Monitor error rate
```

### Automated Canary in CI/CD

The GitHub Actions workflow automates this:

```yaml
- name: Canary Traffic Shift
  strategy:
    matrix:
      canary_percentage: [10, 25, 50, 100]
  steps:
    - run: |
        # Update Nginx weight: green_weight = canary_percentage
        # Then monitor for 5 minutes
        # Auto-rollback if error_rate > baseline + 5%
```

### Manual Canary Shift (if needed)

```bash
# Update Nginx weights manually
# Edit /etc/nginx/conf.d/trading.conf

upstream trading_backend {
    least_conn;
    server trading-engine-blue:8000 weight=10;   # 10% (was 90%)
    server trading-engine-green:8000 weight=90;  # 90% (was 10%)
}

# Reload
nginx -t && systemctl reload nginx

# Monitor for 5 minutes
watch -n 1 'curl -s http://localhost:9090/api/v1/query?query=rate\(binance_api_errors_total\[5m\]\) | jq .'

# If all stable, continue to next shift
# If errors spike, rollback immediately (see rollback section)
```

---

## Rollback Procedures

### Automatic Rollback (Triggered During Canary)

**When:**
- Error rate > baseline + 5% for 2 consecutive minutes
- Health check failure (`/health/ready` returns 503)
- Critical exception in logs

**Automatic Actions:**
1. GitHub Actions detects failure
2. Immediately shifts 100% traffic back to Blue
3. Stops Green container
4. Slack alert: "🚨 ROLLBACK: v1.0.1 → v1.0.0"
5. Retains Green logs for debugging

### Manual Rollback (One-Command)

```bash
# SSH to production server
ssh deploy@PROD_SERVER

# Set all traffic back to Blue
cat > /etc/nginx/conf.d/trading.conf << 'EOF'
upstream trading_backend {
    least_conn;
    server trading-engine-blue:8000 weight=100;  # 100% traffic to Blue
}
EOF

# Test and reload
nginx -t && systemctl reload nginx

# Stop Green
docker-compose -f docker-compose.prod.yml down trading-engine-green

# Verify Blue responding
curl http://localhost:8000/health/ready

# Log rollback
echo "$(date '+%Y-%m-%d %H:%M:%S') - Rollback to v1.0.0" >> docs/DEPLOYMENT_LOG.md

# Alert team
echo "Rollback complete. Investigate and replan deployment." | \
  curl -X POST -H 'Content-type: application/json' \
  --data '{"text":"🚨 Rollback Complete"}' \
  ${SLACK_WEBHOOK_URL}
```

### Rollback via GitHub (Full CI/CD Undo)

```bash
# Create new git tag pointing to previous release
git tag -a v1.0.0-rollback -m "Rollback from v1.0.1"
git push origin v1.0.0-rollback

# Trigger deployment to v1.0.0
# GitHub Actions: Run workflow → version: v1.0.0 → deploy
```

---

## Secrets Rotation

### Monthly API Key Rotation (Binance)

**Timeline:**
- 1st of month: Schedule rotation (Slack reminder)
- Day 1-2: Generate new key in Binance dashboard
- Day 2: Deploy new key to staging, test for 1 hour
- Day 3: Deploy new key to production, test for 1 hour
- Day 4: Revoke old key in Binance dashboard

**Procedure:**

```bash
# Step 1: Generate new API key
# 1. Login to Binance Dashboard: https://www.binance.com/en/user/settings/api-management
# 2. Create new API key
# 3. Configure IP whitelist: DEPLOYMENT_SERVER_IP
# 4. Note new key and secret

# Step 2: Update GitHub Secrets
# 1. Go to repo Settings → Secrets and variables → Actions
# 2. Update: PROD_BINANCE_API_KEY = <new_key>
# 3. Update: PROD_BINANCE_API_SECRET = <new_secret>

# Step 3: Deploy with new key (automatic via CI/CD)
# 1. Create commit: "chore: rotate API keys (monthly)"
# 2. Push to main
# 3. GitHub Actions workflow runs, picks up new secrets
# 4. Deployment proceeds with new credentials

# Step 4: Verify trading works
# After 1 hour in production:
# - Check trading signals generating: curl localhost:9090/api/v1/query?query=trading_signal_count
# - Check order execution: curl localhost:8000/portfolio/trades?limit=10
# - Check API errors: curl localhost:9090/api/v1/query?query=rate\(binance_api_errors_total\[5m\]\)

# Step 5: Revoke old key
# 1. Login to Binance Dashboard
# 2. Delete old API key
# 3. Confirm deletion
```

**Procedure Automation (Future):**

```yaml
# .github/workflows/rotate-secrets.yml (Phase 2)
name: Monthly Secret Rotation
on:
  schedule:
    - cron: '0 2 1 * *'  # 1st of month, 02:00 UTC

jobs:
  rotate:
    runs-on: ubuntu-latest
    steps:
      - name: Notify team
        run: |
          curl -X POST $SLACK_WEBHOOK_URL \
            -d '{"text":"🔄 Starting monthly API key rotation"}'
      
      - name: Wait for manual key generation
        run: sleep 3600  # 1 hour for manual steps
      
      - name: Deploy new key
        run: |
          git tag -a rotation-$(date +%Y-%m-%d) -m "Monthly rotation"
          git push origin rotation-$(date +%Y-%m-%d)
```

### Database Password Rotation (Quarterly)

```bash
# Step 1: Update password in RDS Console
# AWS Console → RDS → Databases → trading-prod
# Modify → Master password → Apply immediately

# Step 2: Update GitHub Secrets
# Secrets → PROD_DATABASE_PASSWORD = <new_password>

# Step 3: Trigger deployment
# New credentials auto-loaded from secrets

# Step 4: Verify database connection
curl -v http://localhost:8000/health/ready
# Expected: 200 OK

# Step 5: Monitor for 1 hour
# Check application logs for connection errors
# Monitor Grafana: database_query_duration_seconds
```

---

## Monitoring & Validation

### Post-Deployment Checklist (First 30 Minutes)

```bash
# 1. Health Check
curl http://localhost:8000/health/ready
# Expected: 200 OK, {"status":"ready"}

# 2. Trading Signals
curl http://localhost:9090/api/v1/query?query=trading_signal_count
# Expected: metric exists, value > 0

# 3. API Connectivity
curl http://localhost:9090/api/v1/query?query=binance_api_requests_total
# Expected: requests > 0

# 4. Error Rate
curl http://localhost:9090/api/v1/query?query=rate\(binance_api_errors_total\[5m\]\)
# Expected: error rate ≤ 1%

# 5. Order Execution
curl http://localhost:9090/api/v1/query?query=execution_order_latency_seconds
# Expected: P95 latency < 500ms

# 6. Portfolio State
curl http://localhost:8000/portfolio/metrics
# Expected: {"total_balance": X, "exposure": Y, "pnl": Z}
```

### Key Metrics to Monitor (24 Hours Post-Deployment)

| Metric | Baseline | Alert Threshold | Check Every |
|--------|----------|-----------------|-------------|
| API Error Rate | <1% | >5% | 5 minutes |
| Order Latency P95 | 200ms | >500ms | 5 minutes |
| Trading Signal Rate | ~10/hour | 0 for 30min | 5 minutes |
| Database Latency | <50ms | >200ms | 10 minutes |
| Memory Usage | ~500MB | >1GB | 10 minutes |
| CPU Usage | <30% | >70% | 10 minutes |

### Grafana Dashboard Validation

1. **Login:** http://localhost:3000 (admin / password)
2. **Dashboard:** Select "Trading System"
3. **Panels to Check:**
   - ✓ Portfolio Value: Stable or expected trend
   - ✓ Win Rate: Showing recent trades
   - ✓ Order Latency: P95 < 500ms
   - ✓ API Error Rate: ~0%
   - ✓ Signal Generation: Active and regular

---

## Incident Response

### Level 1: High Error Rate (>5%)

**Detection:** Automatic alert from canary shift

**Immediate Action:**
```bash
# 1. Slack notification sent automatically
# 2. GitHub Actions auto-rollback triggered
# 3. Manual verification:

# Check error logs
docker logs trading-engine-green | grep -i error | tail -20

# Query specific errors
curl 'http://localhost:9090/api/v1/query_range?query=binance_api_errors_total&start=..&end=..&step=1m'

# If not auto-rolled back, execute manual rollback
# (See Rollback section above)
```

**Post-Incident:**
1. Slack notification: "🚨 Incident: High error rate"
2. Incident channel created automatically
3. Team investigates root cause
4. Fix deployed to `T-XXX-fix` branch
5. Test in staging for 2+ hours
6. Re-attempt production deployment

### Level 2: Database Connectivity Loss

**Detection:** `/health/ready` returns 503

**Immediate Actions:**
```bash
# 1. Check database status
psql -h PROD_DB_HOST -U trading -c "SELECT 1;"

# 2. If connection succeeds, restart application
docker-compose -f docker-compose.prod.yml restart trading-engine-blue

# 3. If database down, check AWS RDS:
# - AWS Console → RDS → Monitoring
# - CPU, connections, storage
# - Reboot instance if needed

# 4. Failover to replica (if multi-AZ)
# - RDS Failover button in console
# - Automatic DNS update (no code change needed)

# 5. Test connection again
psql -h PROD_DB_HOST -U trading -c "SELECT version();"
```

**Recovery Time:** <5 minutes (RDS automatic failover)

### Level 3: Complete System Failure

**Definition:** All services down, unable to recover

**Immediate Actions:**
```bash
# 1. Alert team (Slack, PagerDuty)
# 2. Switch to manual trading (if applicable)
# 3. Restore from backup:

# Check RDS backup status
aws rds describe-db-snapshots --db-instance-identifier trading-prod

# Restore from latest snapshot
aws rds restore-db-instance-from-db-snapshot \
  --db-instance-identifier trading-prod-restore \
  --db-snapshot-identifier trading-prod-backup-YYYY-MM-DD

# Point application to restored instance
# Update .env PROD_DATABASE_PASSWORD and redeploy
```

**Recovery Time:** 15-30 minutes (restore from snapshot + redeploy)

---

## Troubleshooting

### Issue: Deployment Hangs at Production Approval

**Symptoms:** Workflow stuck, no approval showing

**Solution:**
```bash
# Check GitHub environment protection rules
# Settings → Environments → Production → Edit

# Verify:
- [ ] Environment is created
- [ ] Deployment branches: include main
- [ ] Protection rules: configured correctly

# If stuck:
# 1. Cancel workflow
# 2. Fix environment settings
# 3. Restart workflow
```

### Issue: Canary Error Rate False Positive

**Symptoms:** Rollback triggered but application is actually healthy

**Solution:**
```bash
# Check metric query accuracy
curl 'http://localhost:9090/api/v1/query?query=rate(binance_api_errors_total[5m])'

# Verify baseline calculation
# Error rate should be averaged over 5 minutes

# If false positive:
# 1. Manually shift traffic back to green
# 2. Update canary threshold in deploy.yml
# 3. Re-test deployment
```

### Issue: Docker Image Build Fails

**Symptoms:** Build stage fails with compile errors

**Solution:**
```bash
# Build locally to debug
docker build -t trading-engine:debug -f Dockerfile.prod .

# If builder stage fails:
docker build --target builder -t trading-engine:builder -f Dockerfile.prod .
docker run -it trading-engine:builder /bin/bash
# Debug build issues inside container

# Common issues:
# - Missing system packages: Add to builder apt-get
# - Python package conflicts: Check requirements.txt
# - Test failures: Fix code and retry
```

### Issue: Database Migration Fails

**Symptoms:** `/health/ready` returns 503, logs show migration error

**Solution:**
```bash
# Check migration status
docker-compose exec timescaledb alembic current

# Rollback migration
docker-compose exec timescaledb alembic downgrade -1

# Or restore from snapshot
# (See Level 3 incident response above)
```

### Issue: API Key Expired or Invalid

**Symptoms:** Binance API returns 401, trading stops

**Solution:**
```bash
# Check API key in Secrets Manager
aws secretsmanager get-secret-value --secret-id trading-system/prod/api-keys

# Update GitHub Secrets with new key
# Settings → Secrets and variables → PROD_BINANCE_API_KEY

# Trigger deployment to reload secrets
git commit --allow-empty -m "chore: reload API credentials"
git push origin main
```

---

## Deployment Log Template

```markdown
# Deployment Log

## Deployment: v1.0.0 (2025-11-07)

**Status:** ✅ SUCCESS  
**Duration:** 45 minutes  
**Deployed By:** ivan  
**Approval By:** engineering-lead  

### Timeline
- 14:00 - Workflow triggered (main push)
- 14:01 - Lint stage: ✓ (30 sec)
- 14:02 - Test stage: ✓ (2 min)
- 14:04 - Security stage: ✓ (1 min)
- 14:05 - Build stage: ✓ (3 min, image: 420MB)
- 14:08 - Staging deploy: ✓ (5 min)
- 14:13 - Production approval: ✅ APPROVED
- 14:14 - Blue-green setup: ✓ (1 min)
- 14:30 - Canary shift 100%: ✓ (15 min, no rollbacks)
- 14:45 - Post-deploy validation: ✓ (all checks passed)

### Validation
- ✅ Health checks: PASS
- ✅ Trading signals: 25+ signals/hour
- ✅ API error rate: <0.5%
- ✅ Order latency: P95 = 180ms
- ✅ Database: Connected, 50ms latency
- ✅ Grafana dashboards: All metrics visible

### Notes
- No rollbacks triggered
- Canary shift smooth, no error spikes
- Monitoring alert thresholds may need tuning
- Plan: Review metrics for v1.0.1

### Links
- [GitHub Deployment](https://github.com/IvanHahan/statistical_arbitrage_binance/actions/runs/12345678)
- [Grafana Dashboard](http://grafana:3000/d/trading-system)
- [Error Logs](logs/trading-engine-v1.0.0.log)
```

---

## Quick Reference

### Common Commands

```bash
# Check health
curl http://localhost:8000/health/ready

# View logs
docker logs trading-engine-blue | tail -50
docker logs trading-engine-green | tail -50

# Metrics query
curl 'http://localhost:9090/api/v1/query?query=up'

# Restart service
docker-compose restart trading-engine-blue

# Database query
psql -h PROD_DB_HOST -U trading -c "SELECT COUNT(*) FROM trades;"

# Rollback immediately
# Edit /etc/nginx/conf.d/trading.conf: set weight=100 for blue, weight=0 for green
# systemctl reload nginx
```

### Contact & Escalation

```
Level 1: Check logs, restart service
Level 2: Page on-call engineer (PagerDuty)
Level 3: Escalate to infrastructure team
Emergency: Slack @trading-platform-oncall
```

---

**Last Reviewed:** 2025-11-07  
**Next Review:** 2025-12-07 (monthly)  
**Owner:** DevOps Team

