#!/usr/bin/env node
'use strict';

const BASE = 'https://demtaiwo1-eng.github.io/';
const API = 'https://eixzrtqqosbyyxxbpvjp.supabase.co/functions/v1/stem-api';

async function read(url, label) {
  const response = await fetch(url, { redirect: 'follow', signal: AbortSignal.timeout(15000), headers: { 'cache-control': 'no-cache' } });
  if (!response.ok) throw new Error(`${label} returned HTTP ${response.status}`);
  return response;
}

async function page(path, marker, label) {
  const response = await read(new URL(path, BASE), label);
  const html = await response.text();
  if (!html.includes(marker)) throw new Error(`${label} loaded but its expected application marker was missing`);
  process.stdout.write(`PASS ${label}\n`);
}

await page('', 'Make a new song', 'STEM homepage');
await page('engineering-room.html', 'engineering-room-mount', 'Engineering Room');
await page('separation.html', 'audio-file', 'Audio separation workspace');


const configResponse = await read(new URL('api-config.js', BASE), 'STEM frontend API configuration');
const config = await configResponse.text();
for (const [label, marker] of [
  ['canonical API base', 'https://eixzrtqqosbyyxxbpvjp.supabase.co/functions/v1/stem-api'],
  ['canonical Supabase project', 'https://eixzrtqqosbyyxxbpvjp.supabase.co'],
  ['private audio bucket', "window.STEM_STORAGE_BUCKET = 'stem-audio-private'"]
]) {
  if (!config.includes(marker)) throw new Error(`STEM frontend config is missing ${label}`);
}
if (/onrender\\.com|neon\\.tech/.test(config)) throw new Error('Legacy hosting endpoint found in public production config');
process.stdout.write('PASS frontend api-config.js · canonical Supabase project, API and private bucket\n');

const healthResponse = await read(`${API}/health`, 'STEM API health');
const health = await healthResponse.json();
if (health.ok !== true || health.database !== 'connected' || health.objectStorage !== true || health.workerConfigured !== true || health.processing !== 'github-actions-cpu') {
  throw new Error('STEM API health did not confirm database, private storage and the GitHub Actions CPU worker');
}
process.stdout.write(`PASS STEM API · Supabase database and private storage connected · ${health.processing}\n`);
process.stdout.write('STEM production smoke gate passed.\n');