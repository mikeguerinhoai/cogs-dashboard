#!/usr/bin/env node
/**
 * HOAi COGS Dashboard Generator
 *
 * Reads data/cogs-data.json and template.html, injects COGS_DATA,
 * writes output/HOAi_COGS_Dashboard.html.
 *
 * Usage:
 *   node cogs-dashboard/generate-cogs.js
 */

const fs = require('fs');
const path = require('path');

const ROOT = __dirname;
const DATA_PATH = path.join(ROOT, 'data', 'cogs-data.json');
const TEMPLATE_PATH = path.join(ROOT, 'template.html');
const OUTPUT_PATH = path.join(ROOT, 'output', 'HOAi_COGS_Dashboard.html');

function main() {
  console.log('[generate-cogs] Starting...');

  // 1. Read data JSON
  if (!fs.existsSync(DATA_PATH)) {
    console.error(`ERROR: ${DATA_PATH} not found. Run fetch-cogs-data.py first.`);
    process.exit(1);
  }
  const data = JSON.parse(fs.readFileSync(DATA_PATH, 'utf8'));
  console.log(`  Data generated at: ${data.generated_at}`);
  console.log(`  Month range: ${data.month_range.start} - ${data.month_range.end} (${data.month_range.count} months)`);

  // Data validation
  if (!data.summary) console.warn('  WARN: summary missing');
  if (!data.monthly) console.warn('  WARN: monthly missing');
  if (!data.voice_detail) console.warn('  WARN: voice_detail missing');
  if (!data.sms_detail) console.warn('  WARN: sms_detail missing');
  if (!data.per_customer) console.warn('  WARN: per_customer missing');
  console.log(`  Per-customer records: ${Object.keys(data.per_customer || {}).length}`);
  console.log(`  OpenAI daily points: ${Object.keys(data.openai_daily || {}).length}`);

  // 2. Read template HTML
  if (!fs.existsSync(TEMPLATE_PATH)) {
    console.error(`ERROR: ${TEMPLATE_PATH} not found.`);
    process.exit(1);
  }
  let html = fs.readFileSync(TEMPLATE_PATH, 'utf8');

  // 3. Inject data
  const dataJson = JSON.stringify(data, null, 2).replace(/<\/script>/gi, '<\\/script>');
  html = html.replace(
    'const COGS_DATA = {};',
    `const COGS_DATA = ${dataJson};`
  );

  // 4. Write output
  const outputDir = path.dirname(OUTPUT_PATH);
  if (!fs.existsSync(outputDir)) {
    fs.mkdirSync(outputDir, { recursive: true });
  }
  fs.writeFileSync(OUTPUT_PATH, html, 'utf8');

  const sizeMb = (Buffer.byteLength(html) / (1024 * 1024)).toFixed(2);
  console.log(`  Output: ${OUTPUT_PATH} (${sizeMb} MB)`);
  console.log('  Done.');
}

main();
