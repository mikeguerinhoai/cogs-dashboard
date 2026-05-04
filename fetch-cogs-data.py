#!/usr/bin/env python3
"""
HOAi COGS Dashboard — Data Fetcher
═══════════════════════════════════
Reuses all computation from generate-cogs-model.py and outputs
structured JSON for the interactive HTML dashboard.

Output: cogs-dashboard/data/cogs-data.json

Usage:
    python cogs-dashboard/fetch-cogs-data.py
"""

import json, sys, os, calendar
from datetime import date, datetime
from pathlib import Path
from collections import defaultdict

from supabase.db import get_cursor
from supabase.queries.sms_token_analysis import get_token_cost_analysis

ROOT = Path(r"C:\Users\MikeGuerin")
SCRIPT_DIR = ROOT / "cogs-dashboard"
OUTPUT_PATH = SCRIPT_DIR / "data" / "cogs-data.json"
VAPI_MONTHLY_DIR = ROOT / "output" / "vapi-monthly"
VAPI_MAIN_CSV = ROOT / "output" / "vapi_cost_export.csv"

# ── Load configs ─────────────────────────────────────────────────────────
with open(ROOT / "unified-financial-model" / "unified-financial-config.json") as f:
    cfg = json.load(f)
with open(SCRIPT_DIR / "cogs-config.json") as f:
    cogs_cfg = json.load(f)

actuals_path = ROOT / "output" / "actual_monthly_volumes.json"
raw_voice_actuals = json.load(open(actuals_path)) if actuals_path.exists() else {}

# ── Load HubSpot pipeline snapshot for deal-level forecast ────────────
SNAPSHOT_PATH = ROOT / "data" / "hubspot_pipeline_snapshot.json"
hs_pipeline_deals = []
hs_pipeline_by_month = defaultdict(list)  # activation_month → [deal, ...]
hs_pipeline_horizon = None  # latest activation month with pipeline data
VOICE_PCT_OF_ACV = cfg.get('projection', {}).get('voice_pct_of_acv', 0.10)  # module default

if SNAPSHOT_PATH.exists():
    with open(SNAPSHOT_PATH) as f:
        hs_snap = json.load(f)
    print(f"Loaded HubSpot pipeline snapshot from {hs_snap['fetched_at']}")
    print(f"  Closed-Won: {len(hs_snap['closed_won'])} deals")
    print(f"  Open Pipeline: {len(hs_snap['open_pipeline'])} deals")

    # Fallback: map MRR to closest package tier (only for deals missing voice_plan)
    pkg_list = sorted(cfg['voice']['packages'].items(), key=lambda x: x[1]['monthly_price'])

    def mrr_to_package(mrr):
        """Find the closest package tier by MRR. Fallback only."""
        best_pkg = pkg_list[0][0]
        best_dist = abs(mrr - pkg_list[0][1]['monthly_price'])
        for pkg_name, pkg_info in pkg_list:
            dist = abs(mrr - pkg_info['monthly_price'])
            if dist < best_dist:
                best_dist = dist
                best_pkg = pkg_name
        return best_pkg

    activation_lag = cfg['growth_model']['activation_lag_months']
    proj = cfg.get('projection', {})
    VOICE_PCT_OF_ACV = proj.get('voice_pct_of_acv', 0.10)

    def _estimate_voice_mrr(deal):
        """Estimate Voice MRR from voice_arr, or fall back to % of total ACV."""
        if deal.get('voice_arr'):
            return deal['voice_arr'] / 12
        acv = deal.get('acv', 0) or deal.get('mrr', 0) * 12
        return (acv * VOICE_PCT_OF_ACV) / 12

    def resolve_package(deal):
        """Use actual voice_plan if set, otherwise fall back to estimated Voice MRR."""
        plan = deal.get('voice_plan', '')
        if plan and plan in cfg['voice']['packages']:
            return plan
        return mrr_to_package(_estimate_voice_mrr(deal))

    # ── Closed-Won deals: use voice_billing_start as activation month, probability = 1.0 ──
    closed_won_count = 0
    for deal in hs_snap.get('closed_won', []):
        billing_start = deal.get('voice_billing_start', '')
        go_live = deal.get('go_live', '')
        close_str = deal.get('close_date', '')

        # Activation priority: voice_billing_start > go_live > close_date + lag
        if billing_start:
            act_key = billing_start[:7]
        elif go_live:
            act_key = go_live[:7]
        elif close_str:
            close_dt = datetime.strptime(close_str, '%Y-%m-%d').date()
            act_y, act_m = close_dt.year, close_dt.month + activation_lag
            while act_m > 12:
                act_m -= 12
                act_y += 1
            act_key = f"{act_y:04d}-{act_m:02d}"
        else:
            continue

        if act_key < '2025-01':
            continue

        voice_arr = deal.get('voice_arr', 0)
        pkg_name = resolve_package(deal)
        pkg_info = cfg['voice']['packages'][pkg_name]

        # Use actual calls_included from deal if set, else fall back to package default
        calls_included = deal.get('calls_included', 0) or pkg_info['included_calls']
        overage_rate = deal.get('overage_rate', 0) or pkg_info['overage_rate']

        enriched = {
            'name': deal['name'],
            'voice_arr': voice_arr,
            'mrr': deal.get('mrr', 0),
            'stage': 'Closed Won',
            'probability': 1.0,
            'weighted_mrr': round(_estimate_voice_mrr(deal)),
            'close_date': close_str,
            'activation_month': act_key,
            'pipeline': deal.get('pipeline', ''),
            'voice_plan': pkg_name,
            'calls_included': calls_included,
            'price_per_call': deal.get('price_per_call', 0),
            'overage_rate': overage_rate,
            'voice_monthly_min': deal.get('voice_monthly_min', 0),
            'deal_type': 'closed_won',
            'voice_billing_start': billing_start,
            'voice_estimated': not bool(voice_arr),
        }
        hs_pipeline_deals.append(enriched)
        hs_pipeline_by_month[act_key].append(enriched)
        closed_won_count += 1

    print(f"  Closed-Won mapped: {closed_won_count} deals")

    # ── Open pipeline deals: voice_billing_start > close_date + lag ──
    open_count = 0
    for deal in hs_snap['open_pipeline']:
        if deal['probability'] <= 0:
            continue
        billing_start = deal.get('voice_billing_start', '')
        close_str = deal.get('close_date', '')

        if billing_start:
            act_key = billing_start[:7]
        elif close_str and close_str >= '2025-01-01':
            close_dt = datetime.strptime(close_str, '%Y-%m-%d').date()
            act_y = close_dt.year
            act_m = close_dt.month + activation_lag
            while act_m > 12:
                act_m -= 12
                act_y += 1
            act_key = f"{act_y:04d}-{act_m:02d}"
        else:
            continue

        voice_arr = deal.get('voice_arr', 0)
        pkg_name = resolve_package(deal)
        pkg_info = cfg['voice']['packages'][pkg_name]

        calls_included = deal.get('calls_included', 0) or pkg_info['included_calls']
        overage_rate = deal.get('overage_rate', 0) or pkg_info['overage_rate']

        enriched = {
            'name': deal['name'],
            'voice_arr': voice_arr,
            'mrr': deal.get('mrr', 0),
            'stage': deal['stage'],
            'probability': deal['probability'],
            'weighted_mrr': round(_estimate_voice_mrr(deal) * deal['probability']),
            'close_date': close_str,
            'activation_month': act_key,
            'pipeline': deal.get('pipeline', ''),
            'voice_plan': pkg_name,
            'calls_included': calls_included,
            'price_per_call': deal.get('price_per_call', 0),
            'overage_rate': overage_rate,
            'voice_monthly_min': deal.get('voice_monthly_min', 0),
            'deal_type': 'open_pipeline',
            'voice_billing_start': billing_start,
            'voice_estimated': not bool(voice_arr),
        }
        hs_pipeline_deals.append(enriched)
        hs_pipeline_by_month[act_key].append(enriched)
        open_count += 1

    print(f"  Open Pipeline mapped: {open_count} deals")

    if hs_pipeline_by_month:
        hs_pipeline_horizon = max(hs_pipeline_by_month.keys())
        print(f"  Total deals mapped: {len(hs_pipeline_deals)} across {len(hs_pipeline_by_month)} months")
        print(f"  Pipeline horizon: {hs_pipeline_horizon}")
        for mo in sorted(hs_pipeline_by_month.keys()):
            deals = hs_pipeline_by_month[mo]
            cw = [d for d in deals if d.get('deal_type') == 'closed_won']
            op = [d for d in deals if d.get('deal_type') == 'open_pipeline']
            cw_arr = sum(d['weighted_mrr'] for d in cw) * 12
            op_arr = sum(d['weighted_mrr'] for d in op) * 12
            print(f"    {mo}: {len(cw)} closed (${cw_arr:,.0f} ARR) + {len(op)} open (${op_arr:,.0f} wtd ARR)")
else:
    print("WARN: No HubSpot pipeline snapshot found — using generic growth model only")

# ── Load Actual OpenAI LLM costs (monthly only — daily removed) ─────────
OPENAI_DIR = Path(r"C:\Users\MikeGuerin\OneDrive - Vantaca, LLC\HOAi - Documents\HOAi SMS\Finance\COGS Model\3.30.2026\Data\OpenAi")
openai_monthly = defaultdict(float)
if OPENAI_DIR.exists():
    for f_path in sorted(OPENAI_DIR.glob("cost_*.json")):
        with open(f_path) as fh:
            payload = json.load(fh)
        for bucket in payload.get("data", []):
            iso = bucket.get("start_time_iso", "")
            if not iso:
                continue
            month_key = iso[:7]
            for result in bucket.get("results", []):
                amt = result.get("amount", {}).get("value", 0)
                openai_monthly[month_key] += amt
    print(f"Loaded OpenAI actuals: {len(openai_monthly)} months, ${sum(openai_monthly.values()):,.2f} total")
else:
    print("WARN: OpenAI billing directory not found, using estimates only")

# ── Load Actual Vapi cost data from CSV exports ──────────────────────
import csv
vapi_monthly_raw = defaultdict(lambda: {
    'calls': 0, 'calls_with_cost': 0,
    'cost_total': 0, 'cost_stt': 0, 'cost_tts': 0,
    'cost_vapi_fee': 0, 'cost_transport': 0, 'cost_llm': 0,
    'llm_prompt_tokens': 0, 'llm_completion_tokens': 0,
    'llm_cached_prompt_tokens': 0, 'tts_characters': 0,
})

def _load_vapi_csv(fpath):
    """Read a single Vapi cost CSV and accumulate into vapi_monthly_raw."""
    with open(fpath, newline='') as fh:
        reader = csv.DictReader(fh)
        for r in reader:
            mk = r.get('month', '')
            if not mk or len(mk) != 7:
                continue
            b = vapi_monthly_raw[mk]
            b['calls'] += 1
            ct = float(r.get('cost_total', 0) or 0)
            b['cost_total'] += ct
            if ct > 0:
                b['calls_with_cost'] += 1
                b['cost_stt'] += float(r.get('cost_stt', 0) or 0)
                b['cost_tts'] += float(r.get('cost_tts', 0) or 0)
                b['cost_vapi_fee'] += float(r.get('cost_vapi_fee', 0) or 0)
                b['cost_transport'] += float(r.get('cost_transport', 0) or 0)
                b['cost_llm'] += float(r.get('cost_llm', 0) or 0)
            b['llm_prompt_tokens'] += int(r.get('llm_prompt_tokens', 0) or 0)
            b['llm_completion_tokens'] += int(r.get('llm_completion_tokens', 0) or 0)
            b['llm_cached_prompt_tokens'] += int(r.get('llm_cached_prompt_tokens', 0) or 0)
            b['tts_characters'] += int(r.get('tts_characters', 0) or 0)

# Load per-month CSVs from output/vapi-monthly/
if VAPI_MONTHLY_DIR.exists():
    for csv_file in sorted(VAPI_MONTHLY_DIR.glob("20*.csv")):
        if csv_file.stem.endswith("Q1"):
            continue  # skip quarterly aggregates
        _load_vapi_csv(csv_file)
# Also load the main export (may overlap with monthly files — dedup by checking if already loaded)
if VAPI_MAIN_CSV.exists() and not any(VAPI_MONTHLY_DIR.glob("20*.csv")):
    _load_vapi_csv(VAPI_MAIN_CSV)

vapi_months_loaded = sorted(k for k, v in vapi_monthly_raw.items() if v['calls_with_cost'] > 0)
print(f"Loaded Vapi actuals: {len(vapi_months_loaded)} months with cost data, {sum(v['calls'] for v in vapi_monthly_raw.values()):,} total calls sampled")
for mk in vapi_months_loaded:
    b = vapi_monthly_raw[mk]
    avg = b['cost_total'] / b['calls_with_cost'] if b['calls_with_cost'] else 0
    print(f"  {mk}: {b['calls']:,} sampled, {b['calls_with_cost']:,} w/cost, ${b['cost_total']:.2f} total, ${avg:.4f}/call")

TODAY = date(2026, 3, 30)

# ── Month range: May 2025 → Mar 2027 ────────────────────────────────────
MONTHS = []
y, m = 2025, 5
for _ in range(23):
    MONTHS.append(date(y, m, 1))
    m += 1
    if m > 12: m = 1; y += 1

N = len(MONTHS)
LABELS = [d.strftime("%b '%y") for d in MONTHS]
KEYS = [d.strftime("%Y-%m") for d in MONTHS]

# ── Extract config values ────────────────────────────────────────────────
voice_cogs = cfg["voice"]["cogs_components"]
voice_pkgs = cfg["voice"]["packages"]
voice_contracts = cfg["voice"]["customer_contracts"]
cx = cfg["voice"]["cx_ftes"]
sms_cogs_cfg = cfg["sms"]["cogs_components"]
sms_tiers = cfg["sms"]["pricing_tiers"]
webchat_cogs = cfg["webchat"]["cogs_components"]
scenarios = cfg["hedge_scenarios"]
proj = cfg["projection"]
growth = cfg["growth_model"]

# ── SMS GTM Ramp Config ──────────────────────────────────────────────────
sms_ramp_cfg = cfg.get('sms_ramp', {})
sms_scenario = sms_ramp_cfg.get('scenarios', {}).get(sms_ramp_cfg.get('active_scenario', ''), {})
sms_milestones = sms_scenario.get('milestones', {})
sms_tier_mix = sms_ramp_cfg.get('tier_mix', {})
sms_ramp_tiers = sms_ramp_cfg.get('tiers', {})
sms_weighted_mrr = sum(sms_ramp_tiers[t]['monthly_price'] * pct for t, pct in sms_tier_mix.items() if t in sms_ramp_tiers)
if sms_milestones:
    print(f"\nSMS Ramp: {sms_scenario.get('label', 'N/A')} | Weighted MRR: ${sms_weighted_mrr:,.0f}")
    for mk, ct in sorted(sms_milestones.items()):
        print(f"  {mk}: {ct} customers")
# ── Webchat GTM Ramp Config ─────────────────────────────────────────────
wc_ramp_cfg = cfg.get('webchat_ramp', {})
wc_scenario = wc_ramp_cfg.get('scenarios', {}).get(wc_ramp_cfg.get('active_scenario', ''), {})
wc_milestones = wc_scenario.get('milestones', {})
wc_sessions_per_cust = wc_ramp_cfg.get('sessions_per_customer', 500)
wc_rev_per_session = wc_ramp_cfg.get('revenue_per_session', 0.10)
if wc_milestones:
    print(f"\nWebchat Ramp: {wc_scenario.get('label', 'N/A')} | {wc_sessions_per_cust} sessions/customer @ ${wc_rev_per_session}/session")
    for mk, ct in sorted(wc_milestones.items()):
        print(f"  {mk}: {ct} customers")

overhead = cfg["overhead_allocation"]
benchmarks = cfg["benchmarks"]

# ── Config → Supabase name mapping ──────────────────────────────────────
CFG_TO_SB = {
    "3.0 Management": "3.0 Management",
    "ACE Property Management": "ACE Property Management, Inc.",
    "ACCU Inc": "ACCU", "AMP HOA Management": "AMPHOA",
    "Alliance HOA Management LLC": "Alliance HOA Management LLC",
    "Alliant": "Alliant", "Alluvia": "Alluvia",
    "Aspire Community Management": "Aspire Community Management",
    "Association Services of Washington": "Association Services of Washington",
    "Atmos Living Management Group": "Atmos Living Management Group",
    "Blue Door Realty": "Blue Door Realty", "CAMCO": "CAMCO",
    "Centennial Consulting Group": "Centennial Consulting Group",
    "Community ACE": "ACE",
    "Community Management Specialists Inc": "Community Management Specialists Inc",
    "Community Management, LLC": "CMGT",
    "Compass Rose of North Texas": "Compass Rose of North Texas",
    "EJF": "EJF", "Eclipse": "Eclipse Community Management",
    "FiveCircle Property Mgmt": "FiveCircle Property Management",
    "FiveKeys Community Management": "FiveKeys Community Management",
    "HOA Accounting Services": "HOA Accounting Services, Inc.",
    "HOA Assist": "HOA Assist", "HOA Solutions": "HOA Solutions",
    "HOALiving": "HOALiving", "IndygoCAM": "IndygoCAM",
    "Interpacific": "Interpacific Asset Management",
    "Island Condo LLC": "Island Condo LLC",
    "Juda, Eskew, & Associates": "Juda, Eskew, & Associates",
    "Kentuckiana Property Management": "Kentuckiana",
    "Keys Property Management": "Keys Property Management",
    "Lang Management": "Lang Management Company",
    "Management Plus": "Management Plus", "Mauzy Management": "Mauzy Management",
    "Mountain Valley Property Management": "Mountain Valley Property Management",
    "New Vision Community Management": "New Vision Community Management",
    "Park Pointe Management Services": "Park Pointe Management Services",
    "Preferred Communities": "Preferred Communities",
    "Premier Community Association Mgmt": "Premier Community Association Management",
    "RCP Management Company": "RCP Management Company",
    "Sage Management LLC": "Sage Management LLC",
    "Silverleaf Management": "Silverleaf Management",
    "Walston Management": "Walston Management",
    "Wilkin Management": "Wilkin Management Group",
    "AER Community Management": "AER Community Management",
}

HS_DATES = {
    "New Vision Community Management": "2025-01-15", "EJF": "2025-06-01",
    "CAMCO": "2025-07-01", "Juda, Eskew, & Associates": "2025-07-15",
    "Aspire Community Management": "2025-08-01", "Silverleaf Management": "2025-06-02",
    "Interpacific": "2025-08-15", "Alliant": "2025-09-01",
    "FiveKeys Community Management": "2025-06-02", "RCP Management Company": "2025-06-30",
    "Association Services of Washington": "2025-05-30",
    "FiveCircle Property Mgmt": "2025-09-30", "Keys Property Management": "2025-08-19",
    "Compass Rose of North Texas": "2025-10-05", "Community ACE": "2025-11-12",
    "Community Management, LLC": "2025-10-23", "HOA Accounting Services": "2025-11-21",
    "HOALiving": "2025-11-25", "Island Condo LLC": "2025-11-22",
    "HOA Assist": "2025-12-22", "HOA Solutions": "2025-11-01",
}

def eff_start(name, c):
    s = datetime.strptime(c['contract_start'], '%Y-%m-%d').date()
    if name in HS_DATES:
        h = datetime.strptime(HS_DATES[name], '%Y-%m-%d').date()
        return min(s, h)
    return s

def sb_calls(cfg_name, month_key):
    sb = CFG_TO_SB.get(cfg_name)
    if sb and sb in raw_voice_actuals:
        return raw_voice_actuals[sb].get(month_key, {}).get('total_calls', 0)
    return 0


# ════════════════════════════════════════════════════════════════════════
# COMPUTE ALL MODEL DATA
# ════════════════════════════════════════════════════════════════════════

customers = sorted(voice_contracts.keys(), key=lambda n: -voice_contracts[n]['carr'])

# ── Voice data ───────────────────────────────────────────────────────────
v_contracted = [0]*N; v_actual = [0]*N; v_overage = [0]*N
v_base_rev = [0]*N; v_overage_rev = [0]*N; v_total_rev = [0]*N
v_cogs_infra = [0]*N; v_cogs_llm = [0]*N; v_cogs_twilio = [0]*N; v_cogs_vapi = [0]*N
v_total_cogs = [0]*N
v_live_logos = [0]*N

CPC_INFRA = voice_cogs['deepgram_stt'] + voice_cogs['cartesia_tts'] + voice_cogs['platform_ai']
CPC_LLM = voice_cogs['openai_llm']
CPC_TWILIO = voice_cogs['twilio_transport']
CPC_VAPI = voice_cogs['vapi_platform']
CPC_TOTAL = CPC_INFRA + CPC_LLM + CPC_TWILIO + CPC_VAPI

# Per-customer data for drill-down
per_customer = {}

for name in customers:
    c = voice_contracts[name]
    start = eff_start(name, c)
    mrr = c['carr'] / 12
    contracted_mo = c['contracted_calls']
    ov_rate = c['overage_rate']
    pkg = c['package']

    # ── Lifecycle fields ──────────────────────────────────────────────
    status = c.get('status', 'active')
    term_date_str = c.get('termination_date')
    ogl = c.get('original_go_live')
    renewal_dt = datetime.strptime(c['renewal_date'], '%Y-%m-%d').date()
    cs_dt = datetime.strptime(c['contract_start'], '%Y-%m-%d').date()
    ogl_dt = datetime.strptime(ogl, '%Y-%m-%d').date() if ogl else None

    cust_data = {
        'name': name,
        'package': pkg,
        'carr': c['carr'],
        'contracted_calls': contracted_mo,
        'overage_rate': ov_rate,
        'contract_start': c['contract_start'],
        'renewal_date': c['renewal_date'],
        'status': status,
        'termination_date': term_date_str,
        'original_go_live': ogl,
        'days_to_renewal': (renewal_dt - TODAY).days if status == 'active' else None,
        'days_pushed': (cs_dt - ogl_dt).days if ogl and ogl != c['contract_start'] else 0,
        'monthly': {}
    }

    for i, md in enumerate(MONTHS):
        me = date(md.year, md.month, calendar.monthrange(md.year, md.month)[1])
        if start > me:
            continue
        # Skip terminated contracts past their termination month
        if status == 'terminated' and term_date_str:
            term_dt = datetime.strptime(term_date_str, '%Y-%m-%d').date()
            if md.replace(day=1) > term_dt.replace(day=1):
                continue
        v_live_logos[i] += 1
        v_contracted[i] += contracted_mo

        actual = sb_calls(name, KEYS[i])
        v_actual[i] += actual

        over = max(0, actual - contracted_mo)
        v_overage[i] += over

        v_base_rev[i] += mrr
        ov_rev = over * ov_rate
        v_overage_rev[i] += ov_rev
        v_total_rev[i] += mrr + ov_rev

        v_cogs_infra[i] += actual * CPC_INFRA
        v_cogs_llm[i] += actual * CPC_LLM
        v_cogs_twilio[i] += actual * CPC_TWILIO
        v_cogs_vapi[i] += actual * CPC_VAPI
        v_total_cogs[i] += actual * CPC_TOTAL

        cust_rev = mrr + ov_rev
        cust_cogs = actual * CPC_TOTAL
        cust_data['monthly'][KEYS[i]] = {
            'actual_calls': actual,
            'contracted_calls': contracted_mo,
            'overage': over,
            'revenue': round(cust_rev, 2),
            'cogs': round(cust_cogs, 2),
            'margin': round(cust_rev - cust_cogs, 2),
            'margin_pct': round((cust_rev - cust_cogs) / cust_rev * 100, 1) if cust_rev else 0,
            'utilization_pct': round(actual / contracted_mo * 100, 1) if contracted_mo else 0,
        }

    per_customer[name] = cust_data

# ── Determine current month index (latest with actual voice data) ────────
current_idx = 0
for i in range(N-1, -1, -1):
    if v_actual[i] > 0:
        current_idx = i
        break

# ════════════════════════════════════════════════════════════════════════
# VOICE PROJECTIONS (Apr '26 → Mar '27)
# ════════════════════════════════════════════════════════════════════════
# Every assumption is from unified-financial-config.json → "projection" and "growth_model"

# Step 1: Compute per-customer trailing utilization from last 3 months with data
cust_utilization = {}
book_utilizations = []
for name in customers:
    c = voice_contracts[name]
    contracted_mo = c['contracted_calls']
    if contracted_mo == 0:
        continue
    # Find last 3 months where this customer was live AND had actual calls
    recent_utils = []
    for i in range(current_idx, max(-1, current_idx - 6), -1):
        mk = KEYS[i]
        md = per_customer[name]['monthly'].get(mk)
        if md and md['actual_calls'] > 0:
            recent_utils.append(md['actual_calls'] / contracted_mo)
            if len(recent_utils) == 3:
                break
    if recent_utils:
        avg_util = sum(recent_utils) / len(recent_utils)
        cust_utilization[name] = avg_util
        book_utilizations.append(avg_util)

book_avg_utilization = sum(book_utilizations) / len(book_utilizations) if book_utilizations else 0.65

# Step 2: Determine best available Vapi CPC from actuals
vapi_actual_cpc_used = False
base_vapi_cpc = CPC_INFRA + CPC_VAPI  # fallback: $0.1685
# Check latest month with Vapi cost data
for mk in reversed(vapi_months_loaded):
    b = vapi_monthly_raw[mk]
    if b['calls_with_cost'] > 0:
        base_vapi_cpc = b['cost_total'] / b['calls_with_cost']
        vapi_actual_cpc_used = True
        break

# Use actual OpenAI per-call cost if available (includes post-call analysis)
# Config CPC_LLM ($0.05) only covers in-call LLM; actuals are typically higher
base_llm_cpc = CPC_LLM  # fallback
# Check openai_monthly (loaded earlier) for latest month with data
for i in range(current_idx, -1, -1):
    oai_cost = openai_monthly.get(KEYS[i], 0)
    if oai_cost > 0 and v_actual[i] > 0:
        base_llm_cpc = oai_cost / v_actual[i]
        break

# Step 3: Project voice calls, revenue, COGS for future months
is_projected = [False] * N
projected_cpc_by_month = [0.0] * N

# Reset projected months — the original actuals loop already set MRR/logos
# for future months (with 0 calls). Clear them so projections start clean.
for i in range(current_idx + 1, N):
    v_contracted[i] = 0; v_actual[i] = 0; v_overage[i] = 0
    v_base_rev[i] = 0; v_overage_rev[i] = 0; v_total_rev[i] = 0
    v_cogs_infra[i] = 0; v_cogs_llm[i] = 0; v_cogs_twilio[i] = 0
    v_cogs_vapi[i] = 0; v_total_cogs[i] = 0; v_live_logos[i] = 0
    # Also clear per-customer entries for projected months
    for name in customers:
        per_customer[name]['monthly'].pop(KEYS[i], None)

for i in range(current_idx + 1, N):
    is_projected[i] = True
    months_out = i - current_idx
    vol_growth = (1 + proj['voice_growth_rate_monthly']) ** months_out

    # CPC declines as LLM costs fall
    llm_cpc_adj = base_llm_cpc * (1 - proj['llm_cost_decline_monthly']) ** months_out
    month_cpc = base_vapi_cpc + llm_cpc_adj + CPC_TWILIO
    projected_cpc_by_month[i] = month_cpc

    # --- Existing customers ---
    for name in customers:
        c = voice_contracts[name]
        start = eff_start(name, c)
        me = date(MONTHS[i].year, MONTHS[i].month,
                   calendar.monthrange(MONTHS[i].year, MONTHS[i].month)[1])
        if start > me:
            continue

        # Hard stop: terminated contracts don't project
        proj_status = c.get('status', 'active')
        proj_term_str = c.get('termination_date')
        if proj_status == 'terminated' and proj_term_str:
            proj_term_dt = datetime.strptime(proj_term_str, '%Y-%m-%d').date()
            if MONTHS[i].replace(day=1) > proj_term_dt.replace(day=1):
                continue

        # Check renewal: if past renewal_date, apply churn probability
        renewal = datetime.strptime(c['renewal_date'], '%Y-%m-%d').date()
        if MONTHS[i] > renewal:
            # Simple churn model: 1.5% per month post-renewal
            months_past_renewal = (MONTHS[i].year - renewal.year) * 12 + MONTHS[i].month - renewal.month
            survival = (1 - proj['monthly_churn_rate']) ** months_past_renewal
            if survival < 0.3:  # effectively churned (>70% cumulative churn probability)
                continue

        contracted_mo = c['contracted_calls']
        mrr = c['carr'] / 12
        ov_rate = c['overage_rate']
        util = cust_utilization.get(name, book_avg_utilization)

        # Projected calls = contracted × utilization × volume growth
        proj_calls = int(contracted_mo * util * vol_growth)
        proj_over = max(0, proj_calls - contracted_mo)

        v_live_logos[i] += 1
        v_contracted[i] += contracted_mo
        v_actual[i] += proj_calls
        v_overage[i] += proj_over

        v_base_rev[i] += mrr
        ov_rev = proj_over * ov_rate
        v_overage_rev[i] += ov_rev
        v_total_rev[i] += mrr + ov_rev

        cogs = proj_calls * month_cpc
        v_cogs_vapi[i] += proj_calls * base_vapi_cpc
        v_cogs_llm[i] += proj_calls * llm_cpc_adj
        v_cogs_twilio[i] += proj_calls * CPC_TWILIO
        v_cogs_infra[i] += 0  # infra bundled into Vapi actual CPC
        v_total_cogs[i] += cogs

        cust_rev = mrr + ov_rev
        per_customer[name]['monthly'][KEYS[i]] = {
            'actual_calls': proj_calls,
            'contracted_calls': contracted_mo,
            'overage': proj_over,
            'revenue': round(cust_rev, 2),
            'cogs': round(cogs, 2),
            'margin': round(cust_rev - cogs, 2),
            'margin_pct': round((cust_rev - cogs) / cust_rev * 100, 1) if cust_rev else 0,
            'utilization_pct': round(proj_calls / contracted_mo * 100, 1) if contracted_mo else 0,
            'is_projected': True,
        }

    # --- New customer pipeline (CUMULATIVE) ---
    # All pipeline deals that activated on or before this month carry forward.
    # Churn is applied based on months since each deal's activation.
    month_key = KEYS[i]
    activation_lag = growth['activation_lag_months']

    # ── REAL PIPELINE DEALS: iterate ALL activation months <= this month ──
    for pipe_month, pipe_deals in sorted(hs_pipeline_by_month.items()):
        if pipe_month > month_key:
            break  # future activations not yet live
        if pipe_month <= KEYS[current_idx]:
            continue  # already counted in actuals

        # Months since this deal cohort activated (for churn)
        pm_date = datetime.strptime(pipe_month + '-01', '%Y-%m-%d').date()
        mk_date = datetime.strptime(month_key + '-01', '%Y-%m-%d').date()
        months_since_activation = (mk_date.year - pm_date.year) * 12 + mk_date.month - pm_date.month

        for deal in pipe_deals:
            prob = deal['probability']

            # Apply churn: survival decays from activation month
            survival = (1 - proj['monthly_churn_rate']) ** months_since_activation
            if survival < 0.3:
                continue  # effectively churned
            eff_prob = prob * survival

            pkg_name = deal.get('voice_plan', '')
            pkg_info = voice_pkgs.get(pkg_name, {})
            contracted = deal.get('calls_included', 0) or pkg_info.get('included_calls', 0)
            pkg_ov = deal.get('overage_rate', 0) or pkg_info.get('overage_rate', 0)

            # Weight everything by stage probability × survival
            base_mrr = _estimate_voice_mrr(deal)
            eff_mrr = base_mrr * eff_prob
            eff_logos = eff_prob  # fractional logo
            proj_calls = int(contracted * book_avg_utilization * vol_growth * eff_prob)
            proj_over = max(0, int((contracted * book_avg_utilization * vol_growth - contracted) * eff_prob))

            v_live_logos[i] += round(eff_logos)
            v_contracted[i] += int(contracted * eff_prob)
            v_actual[i] += proj_calls
            v_overage[i] += proj_over

            v_base_rev[i] += eff_mrr
            ov_rev = proj_over * pkg_ov
            v_overage_rev[i] += ov_rev
            v_total_rev[i] += eff_mrr + ov_rev

            cogs = proj_calls * month_cpc
            v_cogs_vapi[i] += proj_calls * base_vapi_cpc
            v_cogs_llm[i] += proj_calls * llm_cpc_adj
            v_cogs_twilio[i] += proj_calls * CPC_TWILIO
            v_total_cogs[i] += cogs

            # Per-customer entry for dashboard drill-down
            deal_key = f"[PIPE] {deal['name']}"
            if deal_key not in per_customer:
                per_customer[deal_key] = {
                    'name': deal_key,
                    'package': pkg_name,
                    'carr': deal.get('voice_arr', 0) or round(_estimate_voice_mrr(deal) * 12),
                    'contracted_calls': contracted,
                    'monthly': {},
                    'is_pipeline': True,
                    'pipeline_stage': deal['stage'],
                    'pipeline_probability': prob,
                    'voice_estimated': deal.get('voice_estimated', False),
                }
            per_customer[deal_key]['monthly'][month_key] = {
                'actual_calls': proj_calls,
                'contracted_calls': int(contracted * eff_prob),
                'overage': proj_over,
                'revenue': round(eff_mrr + ov_rev, 2),
                'cogs': round(cogs, 2),
                'margin': round(eff_mrr + ov_rev - cogs, 2),
                'margin_pct': round((eff_mrr + ov_rev - cogs) / (eff_mrr + ov_rev) * 100, 1) if (eff_mrr + ov_rev) else 0,
                'utilization_pct': round(proj_calls / contracted * 100, 1) if contracted else 0,
                'is_projected': True,
                'is_pipeline': True,
            }

    # ── GENERIC GROWTH MODEL (CUMULATIVE, beyond pipeline horizon) ──
    # For each month past the pipeline horizon, add NEW logos for that month
    # AND carry forward all generic logos from prior months (with churn).
    if not hs_pipeline_horizon or month_key > hs_pipeline_horizon:
        new_ent = growth['vantaca_new_logos_monthly_ent'] * growth['hoai_attach_rate']
        new_pro = growth['vantaca_new_logos_monthly_pro'] * growth['hoai_attach_rate']

        # Determine the first generic growth month
        if hs_pipeline_horizon:
            first_generic_date = datetime.strptime(hs_pipeline_horizon + '-01', '%Y-%m-%d').date()
            first_generic_month = date(first_generic_date.year + (first_generic_date.month // 12),
                                       ((first_generic_date.month % 12) + 1), 1)
        else:
            first_generic_month = date(MONTHS[current_idx].year +
                                        (MONTHS[current_idx].month // 12),
                                        ((MONTHS[current_idx].month % 12) + 1), 1)

        mk_date = datetime.strptime(month_key + '-01', '%Y-%m-%d').date()

        # Iterate from first generic month through current month — cumulative
        gm = first_generic_month
        while gm <= mk_date:
            months_since = (mk_date.year - gm.year) * 12 + mk_date.month - gm.month
            survival = (1 - proj['monthly_churn_rate']) ** months_since
            if survival < 0.3:
                gm = date(gm.year + (gm.month // 12), ((gm.month % 12) + 1), 1)
                continue

            for seg, count in [('ENT', new_ent), ('PRO', new_pro)]:
                profile = growth['segment_profiles'][seg]
                for pkg_name, pct in profile.items():
                    if pct == 0:
                        continue
                    pkg_info = voice_pkgs[pkg_name]
                    n_logos = count * pct * survival
                    contracted = pkg_info['included_calls']
                    pkg_mrr = pkg_info['monthly_price']
                    pkg_ov = pkg_info['overage_rate']

                    proj_calls = int(contracted * book_avg_utilization * vol_growth * n_logos)
                    proj_over = max(0, int((contracted * book_avg_utilization * vol_growth - contracted) * n_logos))

                    v_live_logos[i] += round(n_logos)
                    v_contracted[i] += int(contracted * n_logos)
                    v_actual[i] += proj_calls
                    v_overage[i] += proj_over

                    rev = pkg_mrr * n_logos + proj_over * pkg_ov
                    v_base_rev[i] += pkg_mrr * n_logos
                    v_overage_rev[i] += proj_over * pkg_ov
                    v_total_rev[i] += rev

                    cogs = proj_calls * month_cpc
                    v_cogs_vapi[i] += proj_calls * base_vapi_cpc
                    v_cogs_llm[i] += proj_calls * llm_cpc_adj
                    v_cogs_twilio[i] += proj_calls * CPC_TWILIO
                    v_total_cogs[i] += cogs

            gm = date(gm.year + (gm.month // 12), ((gm.month % 12) + 1), 1)

print(f"\nProjection engine:")
print(f"  Book avg utilization: {book_avg_utilization:.1%}")
print(f"  Vapi CPC (actual={vapi_actual_cpc_used}): ${base_vapi_cpc:.4f}")
print(f"  Base LLM CPC: ${base_llm_cpc:.4f}")
print(f"  Customers with trailing util: {len(cust_utilization)}/{len(customers)}")
print(f"  Projected months: {sum(is_projected)} (idx {current_idx+1}..{N-1})")
if hs_pipeline_deals:
    pipe_months = [k for k in sorted(hs_pipeline_by_month.keys()) if k in KEYS]
    generic_months = [KEYS[i] for i in range(current_idx + 1, N) if KEYS[i] not in hs_pipeline_by_month and (not hs_pipeline_horizon or KEYS[i] > hs_pipeline_horizon)]
    print(f"  Pipeline source: HubSpot snapshot ({len(hs_pipeline_deals)} deals, cumulative carryover)")
    print(f"  Pipeline months: {', '.join(pipe_months) if pipe_months else 'none in range'}")
    print(f"  Generic growth months: {len(generic_months)} (cumulative)")
else:
    print(f"  Pipeline source: generic growth model (no snapshot)")

# ── Actual OpenAI LLM costs ─────────────────────────────────────────────
# ── Swap in actual OpenAI LLM costs where available ───────────────────
v_openai_actual = [openai_monthly.get(KEYS[i], 0) for i in range(N)]
for i in range(N):
    if v_openai_actual[i] > 0:
        v_total_cogs[i] = v_total_cogs[i] - v_cogs_llm[i] + v_openai_actual[i]
        v_cogs_llm[i] = v_openai_actual[i]

v_openai_per_call = [v_openai_actual[i] / v_actual[i] if v_actual[i] and v_openai_actual[i] else 0 for i in range(N)]

v_overage_pct = [v_overage[i]/v_contracted[i] if v_contracted[i] else 0 for i in range(N)]
v_rev_per_call = [v_total_rev[i]/v_actual[i] if v_actual[i] else 0 for i in range(N)]
v_cost_per_call = [v_total_cogs[i]/v_actual[i] if v_actual[i] else 0 for i in range(N)]
v_calls_per_logo = [v_actual[i]/v_live_logos[i] if v_live_logos[i] else 0 for i in range(N)]

# ── SMS data ─────────────────────────────────────────────────────────────
# ── Live SMS data from Supabase ──────────────────────────────────────────
print("\nFetching live SMS conversation + message counts from Supabase...")
sms_actual_convos = {}
sms_actual_user_msgs = {}
sms_actual_ai_msgs = {}
sms_actual_active_clients = {}

try:
    with get_cursor() as cur:
        # Conversations + message counts: call_logs JOIN message
        # message table is huge (481GB) — filter call_logs by date first
        cur.execute("""
            SELECT
                TO_CHAR(cl.created_at, 'YYYY-MM') AS month,
                COUNT(DISTINCT cl.id) AS convos,
                COUNT(m.id) FILTER (WHERE m.role = 'user') AS user_msgs,
                COUNT(m.id) FILTER (WHERE m.role = 'assistant') AS ai_msgs,
                COUNT(DISTINCT cl.management_company_id) AS active_clients
            FROM call_logs cl
            JOIN message m ON m.chat_id = cl.id
            WHERE cl.channel = 'sms'
              AND cl.created_at >= '2025-01-01'
            GROUP BY 1
            ORDER BY 1
        """)
        for row in cur.fetchall():
            mk = row['month']
            sms_actual_convos[mk] = int(row['convos'])
            sms_actual_user_msgs[mk] = int(row['user_msgs'])
            sms_actual_ai_msgs[mk] = int(row['ai_msgs'])
            sms_actual_active_clients[mk] = int(row['active_clients'])
    print(f"  SMS conversations: {sum(sms_actual_convos.values())} total across {len(sms_actual_convos)} months")
    for mk in sorted(sms_actual_convos.keys()):
        print(f"    {mk}: {sms_actual_convos[mk]} convos, {sms_actual_user_msgs[mk]} user, {sms_actual_ai_msgs[mk]} ai msgs, {sms_actual_active_clients[mk]} clients")
except Exception as e:
    print(f"  WARNING: SMS conversation query failed ({e}), using empty dicts")

# Broadcast data from sms_broadcast_job + sms_broadcast_recipient
print("Fetching live SMS broadcast data from Supabase...")
sms_actual_bcast_jobs = {}
sms_actual_bcast_recipients = {}
sms_actual_bcast_delivered = {}

try:
    with get_cursor() as cur:
        cur.execute("""
            SELECT
                TO_CHAR(j.created_at, 'YYYY-MM') AS month,
                COUNT(DISTINCT j.id) AS jobs,
                COUNT(r.id) AS total_recipients,
                COUNT(r.id) FILTER (WHERE r.status = 'delivered') AS delivered
            FROM sms_broadcast_job j
            JOIN management_company mc ON j.management_company_id = mc.id
            LEFT JOIN sms_broadcast_recipient r ON r.job_id = j.id
            WHERE mc.deleted_at IS NULL
              AND j.created_at >= '2025-01-01'
            GROUP BY 1
            ORDER BY 1
        """)
        for row in cur.fetchall():
            mk = row['month']
            sms_actual_bcast_jobs[mk] = int(row['jobs'])
            sms_actual_bcast_recipients[mk] = int(row['total_recipients'])
            sms_actual_bcast_delivered[mk] = int(row['delivered'])
    print(f"  SMS broadcasts: {sum(sms_actual_bcast_jobs.values())} jobs across {len(sms_actual_bcast_jobs)} months")
    for mk in sorted(sms_actual_bcast_jobs.keys()):
        print(f"    {mk}: {sms_actual_bcast_jobs[mk]} jobs, {sms_actual_bcast_recipients[mk]} recip, {sms_actual_bcast_delivered[mk]} delivered")
except Exception as e:
    print(f"  WARNING: SMS broadcast query failed ({e}), using empty dicts")

SMS_TWOWAY_ROUNDTRIP = 0.0216
SMS_BCAST_PER_RECIP = 0.0108
SMS_FIXED_PER_CLIENT = 10.15
SMS_CPC_A2P_OUT = 0.0025

def interpolate_milestone_customers(month_key, milestones, prev_count):
    """Interpolate customer count between milestone months."""
    sorted_ms = sorted(milestones.items())
    if month_key < sorted_ms[0][0]:
        return prev_count  # before first milestone, use actual/prior data
    if month_key == sorted_ms[0][0]:
        return sorted_ms[0][1]  # at first milestone, use its value
    if month_key >= sorted_ms[-1][0]:
        return sorted_ms[-1][1]  # at or past last milestone, hold flat
    for j in range(len(sorted_ms) - 1):
        if sorted_ms[j][0] <= month_key <= sorted_ms[j+1][0]:
            m0, c0 = sorted_ms[j]
            m1, c1 = sorted_ms[j+1]
            d0 = datetime.strptime(m0 + '-01', '%Y-%m-%d')
            d1 = datetime.strptime(m1 + '-01', '%Y-%m-%d')
            dk = datetime.strptime(month_key + '-01', '%Y-%m-%d')
            frac = (dk - d0).days / max((d1 - d0).days, 1)
            return int(c0 + (c1 - c0) * frac)
    return prev_count

sms_live = [0]*N; sms_convos = [0]*N
sms_user_msgs = [0]*N; sms_ai_msgs = [0]*N; sms_twoway_msgs = [0]*N
sms_bcast_jobs = [0]*N; sms_bcast_recipients = [0]*N; sms_bcast_delivered = [0]*N
sms_rev = [0]*N
sms_cogs_twoway_var = [0]*N; sms_cogs_bcast_var = [0]*N
sms_cogs_a2p = [0]*N; sms_cogs_fixed = [0]*N; sms_cogs_llm = [0]*N
sms_total_cogs = [0]*N; sms_var_cogs = [0]*N; sms_msgs = [0]*N

for i, mk in enumerate(KEYS):
    convos = sms_actual_convos.get(mk, 0)
    u_msgs = sms_actual_user_msgs.get(mk, 0)
    a_msgs = sms_actual_ai_msgs.get(mk, 0)
    bcast_recip = sms_actual_bcast_recipients.get(mk, 0)
    bcast_deliv = sms_actual_bcast_delivered.get(mk, 0)
    bcast_j = sms_actual_bcast_jobs.get(mk, 0)
    clients = sms_actual_active_clients.get(mk, 0)
    has_actual = convos > 0 or bcast_recip > 0

    if has_actual:
        sms_convos[i] = convos; sms_user_msgs[i] = u_msgs; sms_ai_msgs[i] = a_msgs
        sms_twoway_msgs[i] = u_msgs + a_msgs
        sms_bcast_jobs[i] = bcast_j; sms_bcast_recipients[i] = bcast_recip
        sms_bcast_delivered[i] = bcast_deliv; sms_live[i] = clients
    elif MONTHS[i] >= date(2026, 4, 1):
        # Customer count from GTM ramp milestones (interpolated) or legacy fallback
        if sms_milestones:
            sms_live[i] = interpolate_milestone_customers(mk, sms_milestones, sms_live[i-1] if i > 0 else 0)
        else:
            sms_live[i] = min((sms_live[i-1] if i > 0 else 0) + 1, 20)

        # Scale volume proportional to customer growth
        prev_clients = sms_live[i-1] if i > 0 else 1
        growth_factor = sms_live[i] / prev_clients if prev_clients > 0 else 1
        prev_convos = sms_convos[i-1] if i > 0 else 0
        sms_convos[i] = int(prev_convos * growth_factor) if prev_convos > 0 else int(sms_live[i] * 50)
        msg_ratio = 1.6
        sms_twoway_msgs[i] = int(sms_convos[i] * msg_ratio)
        sms_user_msgs[i] = int(sms_twoway_msgs[i] * 0.37)
        sms_ai_msgs[i] = sms_twoway_msgs[i] - sms_user_msgs[i]
        prev_bcast = sms_bcast_recipients[i-1] if i > 0 else 0
        sms_bcast_recipients[i] = int(prev_bcast * growth_factor) if prev_bcast > 0 else int(sms_live[i] * 200)
        sms_bcast_delivered[i] = int(sms_bcast_recipients[i] * 0.29)
        sms_bcast_jobs[i] = int(sms_bcast_jobs[i-1] * (growth_factor ** 0.5)) if i > 0 and sms_bcast_jobs[i-1] else int(sms_live[i] * 5)

    sms_msgs[i] = sms_twoway_msgs[i] + sms_bcast_recipients[i]
    sms_cogs_twoway_var[i] = sms_user_msgs[i] * SMS_TWOWAY_ROUNDTRIP
    sms_cogs_bcast_var[i] = sms_bcast_recipients[i] * SMS_BCAST_PER_RECIP
    total_segments = (sms_user_msgs[i] * 2) + sms_ai_msgs[i] + sms_bcast_recipients[i]
    sms_cogs_a2p[i] = total_segments * SMS_CPC_A2P_OUT
    sms_cogs_fixed[i] = sms_live[i] * SMS_FIXED_PER_CLIENT
    # sms_cogs_llm populated below from Supabase
    sms_var_cogs[i] = sms_cogs_twoway_var[i] + sms_cogs_bcast_var[i] + sms_cogs_a2p[i]
    # Revenue: milestone-based customer count × weighted avg MRR per customer
    if not has_actual and sms_weighted_mrr:
        sms_rev[i] = sms_live[i] * sms_weighted_mrr
    elif sms_weighted_mrr:
        sms_rev[i] = sms_live[i] * sms_weighted_mrr
    else:
        sms_rev[i] = sms_live[i] * 500  # fallback: Basic tier base price

# ── SMS LLM costs from Supabase ──────────────────────────────────────────
print("\nFetching SMS LLM costs from Supabase...")
sms_llm_monthly = {}
sms_months_with_data = [mk for mk, v in sms_actual_convos.items() if v > 0]
for mk in sms_months_with_data:
    y, m = mk.split('-')
    start = f"{mk}-01"
    nm = int(m) + 1; ny = int(y)
    if nm > 12: nm = 1; ny += 1
    end = f"{ny}-{nm:02d}-01"
    try:
        result = get_token_cost_analysis(start, end, channel='sms', skip_messages=True)
        if result and result['aggregate']['total_cost_usd'] > 0:
            sms_llm_monthly[mk] = result['aggregate']['total_cost_usd']
            print(f"  {mk}: ${result['aggregate']['total_cost_usd']:.2f}")
    except Exception as e:
        print(f"  {mk}: query failed ({e})")

# Compute latest per-convo LLM cost for projections
latest_sms_llm_per_convo = 0
for mk in reversed(sorted(sms_llm_monthly.keys())):
    c = sms_actual_convos.get(mk, 0)
    if c > 0:
        latest_sms_llm_per_convo = sms_llm_monthly[mk] / c
        break

# Populate sms_cogs_llm and recompute totals
for i, mk in enumerate(KEYS):
    if mk in sms_llm_monthly:
        sms_cogs_llm[i] = sms_llm_monthly[mk]
    elif MONTHS[i] >= date(2026, 4, 1) and sms_convos[i] > 0:
        sms_cogs_llm[i] = sms_convos[i] * latest_sms_llm_per_convo
    sms_total_cogs[i] = sms_var_cogs[i] + sms_cogs_fixed[i] + sms_cogs_llm[i]

sms_var_per_convo = [sms_var_cogs[i]/sms_convos[i] if sms_convos[i] else 0 for i in range(N)]
sms_loaded_per_convo = [sms_total_cogs[i]/sms_convos[i] if sms_convos[i] else 0 for i in range(N)]

# ── Per-message-type COGS (for SMS Deep Dive table) ─────────────────────
SMS_HALF_ROUNDTRIP = SMS_TWOWAY_ROUNDTRIP / 2  # $0.0108

sms_cogs_per_user_msg = [0.0]*N
sms_cogs_per_ai_msg = [0.0]*N
sms_cogs_per_bcast_msg = [0.0]*N
sms_llm_per_ai_msg = [0.0]*N

for i in range(N):
    # User message: half roundtrip + 1 A2P segment
    sms_cogs_per_user_msg[i] = SMS_HALF_ROUNDTRIP + SMS_CPC_A2P_OUT  # $0.0133 fixed

    # Broadcast: per-recipient Twilio + 1 A2P segment
    sms_cogs_per_bcast_msg[i] = SMS_BCAST_PER_RECIP + SMS_CPC_A2P_OUT  # $0.0133 fixed

    # AI message: half roundtrip + 1 A2P segment + LLM per AI msg
    llm_per_ai = sms_cogs_llm[i] / sms_ai_msgs[i] if sms_ai_msgs[i] > 0 else 0
    sms_llm_per_ai_msg[i] = llm_per_ai
    sms_cogs_per_ai_msg[i] = SMS_HALF_ROUNDTRIP + SMS_CPC_A2P_OUT + llm_per_ai

# ── Webchat Actual LLM costs from Supabase ────────────────────────────────
print("\nFetching webchat actual LLM costs from Supabase...")
WEBCHAT_MODEL_PRICING = {
    # (input $/1M, output $/1M)
    'gpt-5.2': (2.50, 10.00),
    'gpt-5.4': (2.50, 10.00),
    'gpt-5-chat': (2.50, 10.00),
    'gpt-5.2-chat': (2.50, 10.00),
    'gpt-5.4-mini': (0.40, 1.60),
    'gpt-4.1': (2.00, 8.00),
    'gpt-4.1-mini': (0.40, 1.60),
    'gpt-4.1-nano': (0.10, 0.40),
    'gpt-oss-120b': (1.00, 4.00),
    'openai/gpt-oss-120b': (1.00, 4.00),
    'openai/gpt-oss-20b': (0.20, 0.80),
    'claude-sonnet-4.5': (3.00, 15.00),
    'claude-sonnet-4-5-20250929': (3.00, 15.00),
    'claude-haiku-4-5-20251001': (0.80, 4.00),
    'anthropic/haiku-4.5': (0.80, 4.00),
    'anthropic/claude-haiku-4.5': (0.80, 4.00),
    'gemini-3-flash': (0.15, 0.60),
    'google/gemini-3-flash': (0.15, 0.60),
    'gemini-2.5-flash': (0.15, 0.60),
    'google/gemini-2.5-flash-lite': (0.075, 0.30),
    'glm-4.7': (0.50, 2.00),
    'zai/glm-4.7': (0.50, 2.00),
    'kimi-k2.5': (0.50, 2.00),
    'minimax-m2.1': (0.50, 2.00),
}
WEBCHAT_MODEL_FALLBACK = (1.00, 4.00)

wc_actual_sessions = {}
wc_actual_cost = {}
wc_actual_cost_per_session = {}
wc_actual_companies = {}

try:
    with get_cursor() as cur:
        cur.execute("""
            SELECT
                TO_CHAR(c.created_at, 'YYYY-MM') AS month,
                COALESCE(a.model, 'unknown') AS model,
                COUNT(DISTINCT c.id) AS sessions,
                COALESCE(SUM(a.prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(a.completion_tokens), 0) AS completion_tokens,
                COUNT(DISTINCT c.management_company_id) AS companies
            FROM chat c
            LEFT JOIN ai_usage_log a ON a.chat_id = c.id AND a.total_tokens > 0
            WHERE c.type = 'webchat'
              AND c.created_at >= '2025-01-01'
            GROUP BY 1, 2
            ORDER BY 1, 2
        """)
        # Accumulate per-month across models
        _wc_month_cost = defaultdict(float)
        _wc_month_sessions = defaultdict(set)  # track session IDs aren't available, use count
        _wc_month_companies = defaultdict(int)
        _wc_month_session_count = defaultdict(int)
        for row in cur.fetchall():
            mk = row['month']
            model = row['model'] or 'unknown'
            sessions = int(row['sessions'])
            prompt_tok = int(row['prompt_tokens'])
            comp_tok = int(row['completion_tokens'])
            companies = int(row['companies'])
            # Apply model pricing
            in_rate, out_rate = WEBCHAT_MODEL_PRICING.get(model, WEBCHAT_MODEL_FALLBACK)
            cost = (prompt_tok * in_rate + comp_tok * out_rate) / 1_000_000
            _wc_month_cost[mk] += cost
            _wc_month_session_count[mk] = max(_wc_month_session_count[mk], sessions)  # sessions overlap across models
            _wc_month_companies[mk] = max(_wc_month_companies[mk], companies)

    # Deduplicate: re-query for total distinct sessions per month (not per model)
    with get_cursor() as cur:
        cur.execute("""
            SELECT
                TO_CHAR(c.created_at, 'YYYY-MM') AS month,
                COUNT(DISTINCT c.id) AS sessions,
                COUNT(DISTINCT c.management_company_id) AS companies
            FROM chat c
            WHERE c.type = 'webchat'
              AND c.created_at >= '2025-01-01'
            GROUP BY 1 ORDER BY 1
        """)
        for row in cur.fetchall():
            mk = row['month']
            _wc_month_session_count[mk] = int(row['sessions'])
            _wc_month_companies[mk] = int(row['companies'])

    for mk in sorted(_wc_month_cost.keys()):
        sessions = _wc_month_session_count.get(mk, 0)
        cost = _wc_month_cost[mk]
        wc_actual_sessions[mk] = sessions
        wc_actual_cost[mk] = cost
        wc_actual_companies[mk] = _wc_month_companies.get(mk, 0)
        if sessions > 0:
            wc_actual_cost_per_session[mk] = cost / sessions
        print(f"  {mk}: {sessions} sessions, ${cost:.2f} LLM cost, ${cost/sessions:.4f}/session" if sessions else f"  {mk}: 0 sessions, ${cost:.2f} LLM cost")

    if wc_actual_cost:
        print(f"  Webchat actuals: {len(wc_actual_cost)} months, ${sum(wc_actual_cost.values()):,.2f} total LLM cost")
    else:
        print("  No webchat actual data found")
except Exception as e:
    print(f"  WARNING: Webchat actual query failed ({e}), using model only")

# ── Webchat ──────────────────────────────────────────────────────────────
wc_live = [0]*N; wc_sessions = [0]*N; wc_rev = [0]*N; wc_cogs = [0]*N
for i, mk in enumerate(KEYS):
    if wc_milestones:
        wc_live[i] = interpolate_milestone_customers(mk, wc_milestones, wc_live[i-1] if i > 0 else 0)
    else:
        # Fallback: old linear ramp starting July 2026
        md = MONTHS[i]
        if md >= date(2026, 7, 1):
            months_live = (md.year - 2026) * 12 + md.month - 7
            wc_live[i] = min(3 + months_live * 2, 20)
    if wc_live[i] > 0:
        wc_sessions[i] = wc_live[i] * wc_sessions_per_cust
        wc_rev[i] = wc_sessions[i] * wc_rev_per_session
        wc_cogs[i] = wc_sessions[i] * (webchat_cogs['llm_per_conversation'] + webchat_cogs['platform_per_conversation'])

# ── Totals ───────────────────────────────────────────────────────────────
total_rev = [v_total_rev[i] + sms_rev[i] + wc_rev[i] for i in range(N)]
total_direct_cogs = [v_total_cogs[i] + sms_total_cogs[i] + wc_cogs[i] for i in range(N)]

# ── CX Staffing ─────────────────────────────────────────────────────────
cx_ftes = [cx['current']] * N
cx_cost_per_fte_mo = cx['cost_per_fte'] / 12
for i, md in enumerate(MONTHS):
    if md >= date(2026, 10, 1): cx_ftes[i] = 5.0
    elif md >= date(2026, 7, 1): cx_ftes[i] = 4.0
    elif md >= date(2026, 4, 1): cx_ftes[i] = 3.5

cx_total_cost = [cx_ftes[i] * cx_cost_per_fte_mo for i in range(N)]
cx_voice_pct = overhead['voice_pct']
cx_sms_pct = overhead['sms_pct']
cx_webchat_pct = overhead['webchat_pct']
cx_voice = [cx_total_cost[i] * cx_voice_pct for i in range(N)]
cx_sms = [cx_total_cost[i] * cx_sms_pct for i in range(N)]
cx_webchat = [cx_total_cost[i] * cx_webchat_pct for i in range(N)]

total_interactions = [v_actual[i] + sms_convos[i] + wc_sessions[i] for i in range(N)]
cx_cost_per_interaction = [cx_total_cost[i] / total_interactions[i] if total_interactions[i] else 0 for i in range(N)]

# ── Unit Economics ───────────────────────────────────────────────────────
v_contrib_margin = [v_total_rev[i] - v_total_cogs[i] for i in range(N)]
v_contrib_pct = [v_contrib_margin[i]/v_total_rev[i] if v_total_rev[i] else 0 for i in range(N)]
sms_contrib_margin = [sms_rev[i] - sms_total_cogs[i] for i in range(N)]
sms_contrib_pct = [sms_contrib_margin[i]/sms_rev[i] if sms_rev[i] else 0 for i in range(N)]

v_fully_loaded = [(v_total_cogs[i] + cx_voice[i]) / v_actual[i] if v_actual[i] else 0 for i in range(N)]
blended_fully_loaded = [(total_direct_cogs[i] + cx_total_cost[i]) / total_interactions[i] if total_interactions[i] else 0 for i in range(N)]

v_unit_margin = [v_rev_per_call[i] - v_cost_per_call[i] for i in range(N)]

# ── Growth rates ─────────────────────────────────────────────────────────
v_mom_growth = [0] + [(v_actual[i]/v_actual[i-1] - 1) if v_actual[i-1] > 0 else 0 for i in range(1, N)]
sms_mom_growth = [0] + [(sms_convos[i]/sms_convos[i-1] - 1) if sms_convos[i-1] > 0 else 0 for i in range(1, N)]

# ── Gross margin ─────────────────────────────────────────────────────────
gross_margin = [total_rev[i] - total_direct_cogs[i] for i in range(N)]
gross_margin_pct = [gross_margin[i] / total_rev[i] if total_rev[i] else 0 for i in range(N)]

# ── Financial Model: Income Statement + Cash Flow ─────────────────────
fm_cfg = cfg.get("financial_model", {})
FM_DSO = fm_cfg.get("days_sales_outstanding", 30)
FM_DPO = fm_cfg.get("days_payable_outstanding", 30)
FM_TAX_RATE = fm_cfg.get("effective_tax_rate", 0.21)
FM_DA = fm_cfg.get("depreciation_monthly", 0)
FM_CAPEX = fm_cfg.get("capex_monthly", 0)
FM_BEG_CASH = fm_cfg.get("beginning_cash", 0)
FM_ADDL_OPEX = fm_cfg.get("additional_opex", {})
FM_ADDL_OPEX_TOTAL = sum(FM_ADDL_OPEX.values())

# Income Statement
opex_cx = list(cx_total_cost)
opex_addl = [FM_ADDL_OPEX_TOTAL] * N
fm_total_opex = [opex_cx[i] + opex_addl[i] for i in range(N)]
fm_ebitda = [gross_margin[i] - fm_total_opex[i] for i in range(N)]
fm_ebitda_pct = [fm_ebitda[i] / total_rev[i] if total_rev[i] else 0 for i in range(N)]
fm_da = [FM_DA] * N
fm_ebit = [fm_ebitda[i] - fm_da[i] for i in range(N)]
fm_tax = [max(0, fm_ebit[i] * FM_TAX_RATE) for i in range(N)]
fm_net_income = [fm_ebit[i] - fm_tax[i] for i in range(N)]
fm_net_income_pct = [fm_net_income[i] / total_rev[i] if total_rev[i] else 0 for i in range(N)]

# Cash Flow Statement
fm_ar_balance = [total_rev[i] * (FM_DSO / 30) for i in range(N)]
fm_ap_balance = [total_direct_cogs[i] * (FM_DPO / 30) for i in range(N)]
fm_delta_ar = [0] + [fm_ar_balance[i] - fm_ar_balance[i-1] for i in range(1, N)]
fm_delta_ap = [0] + [fm_ap_balance[i] - fm_ap_balance[i-1] for i in range(1, N)]
fm_operating_cf = [fm_net_income[i] + fm_da[i] - fm_delta_ar[i] + fm_delta_ap[i] for i in range(N)]
fm_capex = [FM_CAPEX] * N
fm_fcf = [fm_operating_cf[i] - fm_capex[i] for i in range(N)]
fm_cash_balance = [0] * N
fm_cash_balance[0] = FM_BEG_CASH + fm_fcf[0]
for i in range(1, N):
    fm_cash_balance[i] = fm_cash_balance[i-1] + fm_fcf[i]

print(f"\nFinancial Model:")
print(f"  EBITDA (current): ${fm_ebitda[current_idx]:,.0f} ({fm_ebitda_pct[current_idx]:.1%})")
print(f"  Net Income (current): ${fm_net_income[current_idx]:,.0f} ({fm_net_income_pct[current_idx]:.1%})")
print(f"  FCF (current): ${fm_fcf[current_idx]:,.0f}")
print(f"  Cumulative Cash: ${fm_cash_balance[current_idx]:,.0f}")

# ── Per-Channel Financial Models ──────────────────────────────────────
def build_channel_model(ch_rev, ch_cogs, ch_cx, total_rev_arr):
    """Build per-channel IS: revenue through net income with allocated platform costs."""
    rev_share = [ch_rev[i] / total_rev_arr[i] if total_rev_arr[i] else 0 for i in range(N)]
    gp = [ch_rev[i] - ch_cogs[i] for i in range(N)]
    gp_pct = [gp[i] / ch_rev[i] if ch_rev[i] else 0 for i in range(N)]
    opex_plat = [FM_ADDL_OPEX_TOTAL * rev_share[i] for i in range(N)]
    total_opex = [ch_cx[i] + opex_plat[i] for i in range(N)]
    ebitda = [gp[i] - total_opex[i] for i in range(N)]
    ebitda_pct = [ebitda[i] / ch_rev[i] if ch_rev[i] else 0 for i in range(N)]
    da = [FM_DA * rev_share[i] for i in range(N)]
    ebit = [ebitda[i] - da[i] for i in range(N)]
    tax = [max(0, ebit[i] * FM_TAX_RATE) for i in range(N)]
    ni = [ebit[i] - tax[i] for i in range(N)]
    ni_pct = [ni[i] / ch_rev[i] if ch_rev[i] else 0 for i in range(N)]
    return {
        'rev_share': rev_share, 'gross_profit': gp,
        'gross_margin_pct': gp_pct, 'opex_platform': opex_plat,
        'total_opex': total_opex, 'ebitda': ebitda,
        'ebitda_pct': ebitda_pct, 'depreciation': da,
        'ebit': ebit, 'tax': tax,
        'net_income': ni, 'net_income_pct': ni_pct,
    }

# Voice model
_vm = build_channel_model(v_total_rev, v_total_cogs, cx_voice, total_rev)
_vm.update({
    'revenue': v_total_rev, 'cogs': v_total_cogs, 'cx_alloc': cx_voice,
    'cogs_vapi': v_cogs_vapi, 'cogs_llm': v_cogs_llm,
    'cogs_twilio': v_cogs_twilio, 'cogs_infra': v_cogs_infra,
})

# SMS model
_sm = build_channel_model(sms_rev, sms_total_cogs, cx_sms, total_rev)
_sm.update({
    'revenue': sms_rev, 'cogs': sms_total_cogs, 'cx_alloc': cx_sms,
    'cogs_twoway': sms_cogs_twoway_var, 'cogs_bcast': sms_cogs_bcast_var,
    'cogs_a2p': sms_cogs_a2p, 'cogs_fixed': sms_cogs_fixed,
    'cogs_llm': sms_cogs_llm,
})

# Webchat model
wc_cogs_llm = [wc_sessions[i] * webchat_cogs['llm_per_conversation'] for i in range(N)]
wc_cogs_plat = [wc_sessions[i] * webchat_cogs['platform_per_conversation'] for i in range(N)]
_wm = build_channel_model(wc_rev, wc_cogs, cx_webchat, total_rev)
_wm.update({
    'revenue': wc_rev, 'cogs': wc_cogs, 'cx_alloc': cx_webchat,
    'cogs_llm': wc_cogs_llm, 'cogs_platform': wc_cogs_plat,
})

print(f"\nPer-Channel Models (current month):")
for label, m in [("Voice", _vm), ("SMS", _sm), ("Webchat", _wm)]:
    rev = m['revenue'][current_idx]
    ni = m['net_income'][current_idx]
    rs = m['rev_share'][current_idx]
    print(f"  {label}: Rev ${rev:,.0f} | NI ${ni:,.0f} | Rev Share {rs:.1%}")


# ════════════════════════════════════════════════════════════════════════
# MRR WATERFALL COMPUTATION
# ════════════════════════════════════════════════════════════════════════

def compute_mrr_waterfall(per_customer, keys, current_idx):
    """Decompose monthly voice revenue changes into New/Expansion/Contraction/Churn."""
    waterfall = []
    for i in range(len(keys)):
        if i > current_idx:
            break
        mk = keys[i]
        prev_mk = keys[i - 1] if i > 0 else None

        new_mrr = 0
        expansion = 0
        contraction = 0
        churn = 0
        starting = 0
        ending = 0

        for cname, cdata in per_customer.items():
            cur_mo = cdata['monthly'].get(mk)
            prev_mo = cdata['monthly'].get(prev_mk) if prev_mk else None

            cur_rev = cur_mo['revenue'] if cur_mo else 0
            prev_rev = prev_mo['revenue'] if prev_mo else 0

            if i == 0:
                # First month — all revenue is "starting"
                ending += cur_rev
                continue

            starting += prev_rev

            delta = cur_rev - prev_rev
            if prev_rev == 0 and cur_rev > 0:
                new_mrr += cur_rev
            elif prev_rev > 0 and cur_rev == 0:
                churn += prev_rev
            elif delta > 0:
                expansion += delta
            elif delta < 0:
                contraction += abs(delta)

            ending += cur_rev

        if i == 0:
            waterfall.append({
                'month': mk,
                'starting': 0,
                'new': round(ending, 2),
                'expansion': 0,
                'contraction': 0,
                'churn': 0,
                'ending': round(ending, 2),
                'nrr': 100.0,
            })
        else:
            nrr = round((starting + expansion - contraction - churn) / starting * 100, 1) if starting > 0 else 100.0
            waterfall.append({
                'month': mk,
                'starting': round(starting, 2),
                'new': round(new_mrr, 2),
                'expansion': round(expansion, 2),
                'contraction': round(contraction, 2),
                'churn': round(churn, 2),
                'ending': round(ending, 2),
                'nrr': nrr,
            })

    return waterfall

mrr_waterfall = compute_mrr_waterfall(per_customer, KEYS, current_idx)
latest_nrr = mrr_waterfall[-1]['nrr'] if mrr_waterfall else 100.0
latest_ending_mrr = mrr_waterfall[-1]['ending'] if mrr_waterfall else 0
print(f"\nMRR Waterfall: {len(mrr_waterfall)} months, NRR: {latest_nrr:.1f}%, Ending MRR: ${latest_ending_mrr:,.0f}")

# ════════════════════════════════════════════════════════════════════════
# BILLING VALIDATION (current month only)
# ════════════════════════════════════════════════════════════════════════

billing_validation = []
try:
    current_mk = KEYS[current_idx]
    y, mo = current_mk.split('-')
    nm = int(mo) + 1; ny = int(y)
    if nm > 12: nm = 1; ny += 1
    start_date = f"{current_mk}-01"
    end_date = f"{ny}-{nm:02d}-01"

    with get_cursor() as cur:
        cur.execute("""
            SELECT mc.name,
                   COUNT(*) AS total_calls,
                   COUNT(*) FILTER (WHERE cl.ended_reason IN (
                     'assistant-request-returned-error',
                     'call.in-progress.error-providerfault-custom-llm-llm-failed',
                     'call.in-progress.error-providerfault-transport-never-connected',
                     'call.in-progress.error-vapifault-minimax-voice-failed',
                     'call.in-progress.error-transfer-failed',
                     'pipeline-error-deepgram-transcriber-failed',
                     'call.in-progress.error-vapifault-deepgram-transcriber-failed',
                     'call.in-progress.error-vapifault-worker-not-available',
                     'call.in-progress.error-vapifault-worker-died',
                     'call.in-progress.error-providerfault-custom-llm-500-server-error',
                     'call.in-progress.error-vapifault-transport-never-connected',
                     'pipeline-error-openai-llm-failed',
                     'pipeline-error-openai-voice-failed',
                     'pipeline-error-custom-llm-llm-failed',
                     'silence-timed-out',
                     'twilio-reported-customer-misdialed'
                   )) AS error_calls
            FROM call_logs cl
            JOIN management_company mc ON cl.management_company_id = mc.id
            WHERE cl.created_at >= %s AND cl.created_at < %s
              AND (cl.channel IS NULL OR cl.channel != 'sms')
              AND mc.deleted_at IS NULL
            GROUP BY mc.name
            ORDER BY mc.name
        """, (start_date, end_date))
        sb_errors = {row['name']: {'total': int(row['total_calls']), 'errors': int(row['error_calls'])} for row in cur.fetchall()}

    for cname, cdata in per_customer.items():
        if cdata.get('is_pipeline'):
            continue
        mo_data = cdata['monthly'].get(current_mk)
        if not mo_data:
            continue
        sb_name = CFG_TO_SB.get(cname, cname)
        sb_row = sb_errors.get(sb_name, {'total': 0, 'errors': 0})
        gross_calls = sb_row['total']
        errors = sb_row['errors']
        net_calls = gross_calls - errors
        theoretical_rev = mo_data['revenue']
        # Billing-adjusted: deduct error proportion from revenue
        if gross_calls > 0:
            billing_rev = round(theoretical_rev * (net_calls / gross_calls), 2)
        else:
            billing_rev = theoretical_rev
        delta = round(theoretical_rev - billing_rev, 2)
        delta_pct = round(delta / theoretical_rev * 100, 1) if theoretical_rev > 0 else 0
        billing_validation.append({
            'name': cname,
            'theoretical_revenue': theoretical_rev,
            'billing_revenue': billing_rev,
            'delta': delta,
            'delta_pct': delta_pct,
            'gross_calls': gross_calls,
            'errors': errors,
            'net_calls': net_calls,
        })
    print(f"Billing validation: {len(billing_validation)} customers, {sum(b['errors'] for b in billing_validation)} total errors")
except Exception as e:
    print(f"WARNING: Billing validation query failed ({e}), skipping")

# ════════════════════════════════════════════════════════════════════════
# BUILD JSON PAYLOAD
# ════════════════════════════════════════════════════════════════════════

def r2(v): return round(v, 2)
def r4(v): return round(v, 4)
def rl(arr, digits=2): return [round(x, digits) for x in arr]

# current_idx already set above (latest month with actual voice data, before projections)
prev_idx = max(0, current_idx - 1)

def mom_delta(curr, prev):
    if prev == 0: return 0
    return round((curr - prev) / abs(prev) * 100, 1)

payload = {
    "generated_at": datetime.now().isoformat(),
    "model_version": "v2",
    "month_range": {"start": KEYS[0], "end": KEYS[-1], "count": N},
    "labels": LABELS,
    "keys": KEYS,
    "current_month_idx": current_idx,
    "is_projected": is_projected,

    # ── Projection assumptions (all visible, all configurable) ───────────
    "projection_assumptions": {
        "book_avg_utilization": round(book_avg_utilization, 3),
        "volume_growth_monthly": proj['voice_growth_rate_monthly'],
        "llm_cost_decline_monthly": proj['llm_cost_decline_monthly'],
        "monthly_churn_rate": proj['monthly_churn_rate'],
        "new_customers_per_month": proj['new_customers_per_month'],
        "activation_lag_months": growth['activation_lag_months'],
        "vapi_actual_cpc_used": vapi_actual_cpc_used,
        "base_vapi_cpc": round(base_vapi_cpc, 4),
        "base_llm_cpc": round(base_llm_cpc, 4),
        "projected_cpc_by_month": rl(projected_cpc_by_month, 4),
        "per_customer_utilization": {name: round(u, 3) for name, u in sorted(cust_utilization.items(), key=lambda x: -x[1])},
        "pipeline_source": "hubspot_snapshot" if hs_pipeline_deals else "generic_growth_model",
        "pipeline_horizon": hs_pipeline_horizon,
        "pipeline_snapshot_date": hs_snap['fetched_at'] if SNAPSHOT_PATH.exists() and hs_pipeline_deals else None,
        "voice_pct_of_acv": VOICE_PCT_OF_ACV if hs_pipeline_deals else None,
    },

    # ── Pipeline activation schedule (deal-level traceability) ─────────
    "pipeline_schedule": {
        "deals": hs_pipeline_deals,
        "by_month": {mo: [d['name'] for d in deals] for mo, deals in sorted(hs_pipeline_by_month.items())},
        "horizon": hs_pipeline_horizon,
        "total_weighted_mrr": sum(d['weighted_mrr'] for d in hs_pipeline_deals),
        "deal_count": len(hs_pipeline_deals),
    },

    # ── Summary (Tab 1 KPIs) ────────────────────────────────────────────
    "summary": {
        "total_revenue": r2(total_rev[current_idx]),
        "total_revenue_delta": mom_delta(total_rev[current_idx], total_rev[prev_idx]),
        "total_direct_cogs": r2(total_direct_cogs[current_idx]),
        "total_cogs_delta": mom_delta(total_direct_cogs[current_idx], total_direct_cogs[prev_idx]),
        "gross_margin_pct": round(gross_margin_pct[current_idx] * 100, 1),
        "gross_margin_delta": round((gross_margin_pct[current_idx] - gross_margin_pct[prev_idx]) * 100, 1),
        "llm_actual_per_call": r4(v_openai_per_call[current_idx]),
        "llm_per_call_delta": round((v_openai_per_call[current_idx] - v_openai_per_call[prev_idx]) * 10000, 1) / 100 if v_openai_per_call[prev_idx] else 0,
        "blended_fully_loaded": r4(blended_fully_loaded[current_idx]),
        "blended_loaded_delta": mom_delta(blended_fully_loaded[current_idx], blended_fully_loaded[prev_idx]),
        "cx_cost_per_interaction": r2(cx_cost_per_interaction[current_idx]),
        "cx_cost_delta": mom_delta(cx_cost_per_interaction[current_idx], cx_cost_per_interaction[prev_idx]),
        "voice_revenue": r2(v_total_rev[current_idx]),
        "sms_revenue": r2(sms_rev[current_idx]),
        "webchat_revenue": r2(wc_rev[current_idx]),
        "voice_calls": v_actual[current_idx],
        "sms_convos": sms_convos[current_idx],
        "live_voice_logos": v_live_logos[current_idx],
        "live_sms_logos": sms_live[current_idx],
        "nrr_pct": latest_nrr,
        "ending_mrr": r2(latest_ending_mrr),
    },

    # ── Monthly time series ─────────────────────────────────────────────
    "monthly": {
        "voice_revenue": rl(v_total_rev),
        "sms_revenue": rl(sms_rev),
        "webchat_revenue": rl(wc_rev),
        "total_revenue": rl(total_rev),
        "voice_cogs": rl(v_total_cogs),
        "sms_cogs": rl(sms_total_cogs),
        "webchat_cogs": rl(wc_cogs),
        "total_cogs": rl(total_direct_cogs),
        "gross_margin": rl(gross_margin),
        "gross_margin_pct": rl(gross_margin_pct, 4),
        "cx_cost": rl(cx_total_cost),
        "cx_ftes": cx_ftes,
    },

    # ── Voice detail (Tab 2) — COGS breakdown + unit economics ────────
    "voice_detail": {
        "actual_calls": v_actual,
        "contracted_calls": v_contracted,
        "overage_calls": v_overage,
        "live_logos": v_live_logos,
        "base_revenue": rl(v_base_rev),
        "overage_revenue": rl(v_overage_rev),
        "total_revenue": rl(v_total_rev),
        "cogs_vapi": rl(v_cogs_vapi),
        "cogs_llm": rl(v_cogs_llm),
        "cogs_twilio": rl(v_cogs_twilio),
        "cogs_infra": rl(v_cogs_infra),
        "total_cogs": rl(v_total_cogs),
        "openai_per_call": rl(v_openai_per_call, 4),
        "rev_per_call": rl(v_rev_per_call),
        "cost_per_call": rl(v_cost_per_call, 4),
        "fully_loaded_per_call": rl(v_fully_loaded, 4),
        "contrib_margin_pct": rl(v_contrib_pct, 4),
        "unit_costs": {
            "stt": r4(voice_cogs['deepgram_stt']),
            "tts": r4(voice_cogs['cartesia_tts']),
            "platform_ai": r4(voice_cogs['platform_ai']),
            "infra": r4(CPC_INFRA),  # backward compat: stt + tts + platform_ai
            "llm": r4(CPC_LLM),
            "modeled_llm_per_call": r4(CPC_LLM),
            "twilio": r4(CPC_TWILIO),
            "vapi": r4(CPC_VAPI),
            "total": r4(CPC_TOTAL),
        },
    },

    # ── SMS detail (Tab 3) ──────────────────────────────────────────────
    "sms_detail": {
        "conversations": sms_convos,
        "user_msgs": sms_user_msgs,
        "ai_msgs": sms_ai_msgs,
        "twoway_msgs": sms_twoway_msgs,
        "bcast_jobs": sms_bcast_jobs,
        "bcast_recipients": sms_bcast_recipients,
        "bcast_delivered": sms_bcast_delivered,
        "total_msgs": sms_msgs,
        "active_clients": sms_live,
        "revenue": rl(sms_rev),
        "cogs_twoway_var": rl(sms_cogs_twoway_var, 4),
        "cogs_bcast_var": rl(sms_cogs_bcast_var, 4),
        "cogs_a2p": rl(sms_cogs_a2p, 4),
        "cogs_fixed": rl(sms_cogs_fixed),
        "cogs_llm": rl(sms_cogs_llm),
        "llm_per_convo": rl([sms_cogs_llm[i] / sms_convos[i] if sms_convos[i] > 0 else 0 for i in range(N)], 4),
        "var_cogs": rl(sms_var_cogs, 4),
        "total_cogs": rl(sms_total_cogs),
        "var_per_convo": rl(sms_var_per_convo, 4),
        "loaded_per_convo": rl(sms_loaded_per_convo, 4),
        "contrib_margin_pct": rl(sms_contrib_pct, 4),
        "delivery_rate": [round(sms_bcast_delivered[i]/sms_bcast_recipients[i], 4) if sms_bcast_recipients[i] else 0 for i in range(N)],
        "cogs_per_user_msg": rl(sms_cogs_per_user_msg, 4),
        "cogs_per_ai_msg": rl(sms_cogs_per_ai_msg, 4),
        "cogs_per_bcast_msg": rl(sms_cogs_per_bcast_msg, 4),
        "llm_per_ai_msg": rl(sms_llm_per_ai_msg, 4),
        "twilio_half_roundtrip": r4(SMS_HALF_ROUNDTRIP),
        "a2p_per_segment": r4(SMS_CPC_A2P_OUT),
        "user_msg_cost": r4(SMS_HALF_ROUNDTRIP + SMS_CPC_A2P_OUT),
        "bcast_msg_cost": r4(SMS_BCAST_PER_RECIP + SMS_CPC_A2P_OUT),
        "ramp": {
            "scenario": sms_ramp_cfg.get('active_scenario', 'none'),
            "scenario_label": sms_scenario.get('label', ''),
            "milestones": sms_milestones,
            "tier_mix": sms_tier_mix,
            "weighted_mrr": round(sms_weighted_mrr),
            "tiers": {k: v for k, v in sms_ramp_tiers.items()},
        },
    },

    # ── Webchat detail (Tab: Webchat Deep Dive) — projected months only ─
    "webchat_detail": {
        "sessions": [wc_sessions[i] if wc_sessions[i] > 0 else 0 for i in range(N)],
        "live_logos": [wc_live[i] if wc_sessions[i] > 0 else 0 for i in range(N)],
        "revenue": rl([wc_rev[i] if wc_sessions[i] > 0 else 0 for i in range(N)]),
        "cogs": rl([wc_cogs[i] if wc_sessions[i] > 0 else 0 for i in range(N)]),
        "contrib_margin": rl([(wc_rev[i] - wc_cogs[i]) if wc_sessions[i] > 0 else 0 for i in range(N)]),
        "contrib_margin_pct": rl([((wc_rev[i] - wc_cogs[i]) / wc_rev[i]) if wc_rev[i] else 0 for i in range(N)], 4),
        "rev_per_session": rl([wc_rev[i] / wc_sessions[i] if wc_sessions[i] else 0 for i in range(N)], 4),
        "cogs_per_session": rl([wc_cogs[i] / wc_sessions[i] if wc_sessions[i] else 0 for i in range(N)], 4),
        "fully_loaded_per_session": rl([(wc_cogs[i] + cx_webchat[i]) / wc_sessions[i] if wc_sessions[i] else 0 for i in range(N)], 4),
        "sessions_per_logo": rl([wc_sessions[i] / wc_live[i] if wc_live[i] else 0 for i in range(N)]),
        "unit_costs": {
            "llm": webchat_cogs['llm_per_conversation'],
            "platform": webchat_cogs['platform_per_conversation'],
            "fixed_monthly": webchat_cogs['fixed_monthly'],
            "total": webchat_cogs['llm_per_conversation'] + webchat_cogs['platform_per_conversation'],
        },
        "launch_month_idx": next((i for i in range(N) if wc_live[i] > 0), N),
        "ramp": {
            "milestones": wc_milestones,
            "sessions_per_customer": wc_sessions_per_cust,
            "revenue_per_session": wc_rev_per_session,
            "scenario_label": wc_scenario.get('label', 'N/A'),
        },
        "actuals": {
            "sessions": [wc_actual_sessions.get(KEYS[i], 0) for i in range(N)],
            "llm_cost": rl([wc_actual_cost.get(KEYS[i], 0) for i in range(N)]),
            "cost_per_session": [round(wc_actual_cost_per_session[KEYS[i]], 4) if KEYS[i] in wc_actual_cost_per_session else None for i in range(N)],
            "companies": [wc_actual_companies.get(KEYS[i], 0) for i in range(N)],
        } if wc_actual_cost else None,
    },

    # ── Per-customer (Tab 4) ────────────────────────────────────────────
    "per_customer": per_customer,

    # ── MRR Waterfall (Exec Summary) ─────────────────────────────────
    "mrr_waterfall": mrr_waterfall,

    # ── Billing Validation (Per-Customer expanded) ───────────────────
    "billing_validation": billing_validation,

    # ── Scenarios (Tab 5) ───────────────────────────────────────────────
    "scenarios": {k: v for k, v in scenarios.items()},
    "base_model": {
        "voice_cogs_components": {
            "infra": CPC_INFRA, "llm": CPC_LLM, "twilio": CPC_TWILIO, "vapi": CPC_VAPI,
        },
        "sms_twoway_roundtrip": SMS_TWOWAY_ROUNDTRIP,
        "sms_bcast_per_recip": SMS_BCAST_PER_RECIP,
        "sms_fixed_per_client": SMS_FIXED_PER_CLIENT,
        "cx_cost_per_fte_mo": r2(cx_cost_per_fte_mo),
        "cx_voice_pct": cx_voice_pct,
        "cx_sms_pct": cx_sms_pct,
        "webchat_unit_cost": webchat_cogs['llm_per_conversation'] + webchat_cogs['platform_per_conversation'],
    },

    # ── Base model inputs (for client-side projection engine) ─────────
    "base_model_inputs": {
        "voice_growth_rate_monthly": proj['voice_growth_rate_monthly'],
        "sms_growth_rate_monthly": proj['sms_growth_rate_monthly'],
        "webchat_growth_rate_monthly": proj.get('webchat_growth_rate_monthly', 0),
        "llm_cost_decline_monthly": proj['llm_cost_decline_monthly'],
        "monthly_churn_rate": proj['monthly_churn_rate'],
        "new_customers_per_month": proj['new_customers_per_month'],
        "months_forward": proj['months_forward'],
        "churn_threshold": 0.30,
        "cx_ftes_current": cx['current'],
        "cx_cost_per_fte": cx['cost_per_fte'],
        "cx_fte_ramp_rate": 1.0,
        "overhead_allocation": cfg['overhead_allocation'],
        "financial_model": cfg['financial_model'],
        "base_vapi_cpc": round(base_vapi_cpc, 4),
        "base_llm_cpc": round(base_llm_cpc, 4),
        "book_avg_utilization": round(book_avg_utilization, 3),
        "cpc_twilio": CPC_TWILIO,
        "growth_model": {
            "vantaca_new_logos_monthly_ent": growth['vantaca_new_logos_monthly_ent'],
            "vantaca_new_logos_monthly_pro": growth['vantaca_new_logos_monthly_pro'],
            "hoai_attach_rate": growth['hoai_attach_rate'],
            "activation_lag_months": growth['activation_lag_months'],
            "segment_profiles": growth['segment_profiles'],
        },
        "voice_packages": voice_pkgs,
        "sms_weighted_mrr": round(sms_weighted_mrr, 2),
        "webchat_sessions_per_customer": wc_sessions_per_cust,
        "webchat_rev_per_session": wc_rev_per_session,
        "webchat_unit_cost": webchat_cogs['llm_per_conversation'] + webchat_cogs['platform_per_conversation'],
    },

    # ── Customer seeds (for client-side per-customer projection) ──────
    "customer_seeds": {
        name: {
            "contracted_calls": voice_contracts[name]['contracted_calls'],
            "carr": voice_contracts[name]['carr'],
            "overage_rate": voice_contracts[name]['overage_rate'],
            "package": voice_contracts[name]['package'],
            "trailing_utilization": round(cust_utilization.get(name, book_avg_utilization), 3),
            "renewal_date": voice_contracts[name]['renewal_date'],
            "contract_start": voice_contracts[name]['contract_start'],
            "status": voice_contracts[name].get('status', 'active'),
            "termination_date": voice_contracts[name].get('termination_date'),
            "days_to_renewal": (datetime.strptime(voice_contracts[name]['renewal_date'], '%Y-%m-%d').date() - TODAY).days if voice_contracts[name].get('status', 'active') == 'active' else None,
            "months_live": max(0, (MONTHS[current_idx].year - eff_start(name, voice_contracts[name]).year) * 12
                            + MONTHS[current_idx].month - eff_start(name, voice_contracts[name]).month),
        }
        for name in customers
    },

    # ── Variance & Forecasting (Tab 6) ──────────────────────────────────
    "variance": {
        "voice_mom_growth": rl(v_mom_growth, 4),
        "sms_mom_growth": rl(sms_mom_growth, 4),
        "voice_calls_per_logo": rl(v_calls_per_logo),
    },

    # ── CX detail ───────────────────────────────────────────────────────
    "cx": {
        "ftes": cx_ftes,
        "total_cost": rl(cx_total_cost),
        "voice_alloc": rl(cx_voice),
        "sms_alloc": rl(cx_sms),
        "webchat_alloc": rl(cx_webchat),
        "cost_per_interaction": rl(cx_cost_per_interaction, 4),
        "voice_pct": cx_voice_pct,
        "sms_pct": cx_sms_pct,
        "webchat_pct": cx_webchat_pct,
    },

    # ── Config echo (for what-if recalculation in browser) ──────────────
    "config": {
        "voice_packages": voice_pkgs,
        "sms_tiers": sms_tiers,
        "benchmarks": benchmarks,
        "projection": proj,
        "assumption_ranges": cogs_cfg.get("assumption_ranges", {}),
    },

    # ── Financial Model (Tab 8: Income Statement + Cash Flow) ─────────
    "financial_model": {
        "config": {
            "dso": FM_DSO,
            "dpo": FM_DPO,
            "tax_rate": FM_TAX_RATE,
            "depreciation_monthly": FM_DA,
            "capex_monthly": FM_CAPEX,
            "beginning_cash": FM_BEG_CASH,
            "additional_opex": FM_ADDL_OPEX,
            "additional_opex_total": FM_ADDL_OPEX_TOTAL,
        },
        "income_statement": {
            "revenue": rl(total_rev),
            "voice_revenue": rl(v_total_rev),
            "sms_revenue": rl(sms_rev),
            "webchat_revenue": rl(wc_rev),
            "cogs": rl(total_direct_cogs),
            "voice_cogs": rl(v_total_cogs),
            "sms_cogs": rl(sms_total_cogs),
            "webchat_cogs": rl(wc_cogs),
            "gross_profit": rl(gross_margin),
            "gross_margin_pct": rl(gross_margin_pct, 4),
            "opex_cx": rl(opex_cx),
            "opex_additional": rl(opex_addl),
            "total_opex": rl(fm_total_opex),
            "ebitda": rl(fm_ebitda),
            "ebitda_pct": rl(fm_ebitda_pct, 4),
            "depreciation": rl(fm_da),
            "ebit": rl(fm_ebit),
            "tax": rl(fm_tax),
            "net_income": rl(fm_net_income),
            "net_income_pct": rl(fm_net_income_pct, 4),
            # COGS sub-components (Voice)
            "voice_cogs_vapi": rl(v_cogs_vapi),
            "voice_cogs_llm": rl(v_cogs_llm),
            "voice_cogs_twilio": rl(v_cogs_twilio),
            "voice_cogs_infra": rl(v_cogs_infra),
            # COGS sub-components (SMS)
            "sms_cogs_twoway": rl(sms_cogs_twoway_var, 4),
            "sms_cogs_bcast": rl(sms_cogs_bcast_var, 4),
            "sms_cogs_a2p": rl(sms_cogs_a2p, 4),
            "sms_cogs_fixed": rl(sms_cogs_fixed),
            "sms_cogs_llm": rl(sms_cogs_llm),
            # Cross-channel rollups
            "sms_twilio_total": rl([sms_cogs_twoway_var[i] + sms_cogs_bcast_var[i] for i in range(N)], 4),
            "platform_twilio_total": rl([v_cogs_twilio[i] + sms_cogs_twoway_var[i] + sms_cogs_bcast_var[i] for i in range(N)]),
            "platform_llm_total": rl([v_cogs_llm[i] + sms_cogs_llm[i] for i in range(N)]),
            # CX allocations
            "cx_voice_alloc": rl(cx_voice),
            "cx_sms_alloc": rl(cx_sms),
            "cx_webchat_alloc": rl(cx_webchat),
        },
        "cash_flow": {
            "net_income": rl(fm_net_income),
            "depreciation": rl(fm_da),
            "delta_ar": rl(fm_delta_ar),
            "delta_ap": rl(fm_delta_ap),
            "operating_cf": rl(fm_operating_cf),
            "capex": rl(fm_capex),
            "fcf": rl(fm_fcf),
            "cash_balance": rl(fm_cash_balance),
        },
        "balances": {
            "accounts_receivable": rl(fm_ar_balance),
            "accounts_payable": rl(fm_ap_balance),
        },
        # Per-channel financial models
        "voice_model": {k: rl(v, 4) if isinstance(v, list) else v for k, v in _vm.items()},
        "sms_model": {k: rl(v, 4) if isinstance(v, list) else v for k, v in _sm.items()},
        "webchat_model": {k: rl(v, 4) if isinstance(v, list) else v for k, v in _wm.items()},
    },
}

# ── Write output ─────────────────────────────────────────────────────────
OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
with open(OUTPUT_PATH, 'w') as f:
    json.dump(payload, f, indent=2, default=str)

size_kb = OUTPUT_PATH.stat().st_size / 1024
print(f"Saved: {OUTPUT_PATH} ({size_kb:.1f} KB)")
print(f"  Months: {LABELS[0]} - {LABELS[-1]} ({N} months)")
print(f"  Voice: {len(customers)} customers, ${sum(v_total_rev):,.0f} total rev, {sum(v_actual):,} actual calls")
print(f"  SMS: {sum(sms_convos):,} conversations")
print(f"  Current month: {LABELS[current_idx]} (idx={current_idx})")
print(f"  Per-customer records: {len(per_customer)}")
print(f"  OpenAI monthly actuals: {len(openai_monthly)} months")
