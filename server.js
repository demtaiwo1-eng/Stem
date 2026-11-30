const express = require('express');
const cors = require('cors');
const multer = require('multer');
const rateLimit = require('express-rate-limit');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { randomUUID, timingSafeEqual, scryptSync, randomBytes, createHash } = require('node:crypto');
const { pipeline } = require('node:stream/promises');
const { Pool } = require('pg');
const archiver = require('archiver');
const unzipper = require('unzipper');
const { Upload } = require('@aws-sdk/lib-storage');
const {
  S3Client,
  PutObjectCommand,
  DeleteObjectCommand,
  GetObjectCommand
} = require('@aws-sdk/client-s3');
const { getSignedUrl } = require('@aws-sdk/s3-request-presigner');

const app = express();
// Render terminates TLS and forwards requests through one trusted proxy hop.
// This lets express-rate-limit identify the original client safely.
app.set('trust proxy', 1);
const PORT = Number(process.env.PORT || 8787);
const DATA_DIR = process.env.DATA_DIR || path.join(os.tmpdir(), 'stem-jobs');
const TMP_DIR = path.join(DATA_DIR, 'uploads');
const MAX_UPLOAD_MB = Number(process.env.MAX_UPLOAD_MB || 250);
const MODEL = process.env.STEM_MODEL || 'htdemucs_6s';
const PROCESSOR_MODE = process.env.STEM_PROCESSOR || 'github-actions-cpu';
const RELEASE = process.env.STEM_RELEASE || 'hybrid-free';
const BUCKET = process.env.STEM_BUCKET || 'stem-audio-private';
const ALLOWED_ORIGINS = (process.env.ALLOWED_ORIGIN || 'https://demtaiwo1-eng.github.io')
  .split(',').map(value => value.trim()).filter(Boolean);
const pool = new Pool({
  connectionString: process.env.DATABASE_URL,
  ssl: process.env.DATABASE_SSL === 'disable' ? false : { rejectUnauthorized: false },
  max: Number(process.env.DB_POOL_MAX || 5),
  idleTimeoutMillis: 30000,
  connectionTimeoutMillis: 10000
});
const s3 = new S3Client({
  region: process.env.AWS_REGION || 'us-east-2',
  endpoint: process.env.AWS_ENDPOINT_URL_S3,
  forcePathStyle: process.env.AWS_FORCE_PATH_STYLE !== 'false',
  credentials: process.env.AWS_ACCESS_KEY_ID && process.env.AWS_SECRET_ACCESS_KEY ? {
    accessKeyId: process.env.AWS_ACCESS_KEY_ID,
    secretAccessKey: process.env.AWS_SECRET_ACCESS_KEY
  } : undefined
});
const AUDIO_EXTENSIONS = new Set(['.mp3', '.wav', '.flac', '.m4a', '.aac', '.ogg', '.opus']);
const EXPECTED_STEMS = new Set(['vocals', 'drums', 'bass', 'guitar', 'piano', 'other']);
const MAX_ZIP_TRACKS = Number(process.env.MAX_ZIP_TRACKS || 20);
const MAX_ZIP_UNPACKED_MB = Number(process.env.MAX_ZIP_UNPACKED_MB || 1024);
const apiLimiter = rateLimit({
  windowMs: 15 * 60 * 1000,
  limit: 300,
  standardHeaders: 'draft-8',
  legacyHeaders: false
});
const uploadLimiter = rateLimit({
  windowMs: 60 * 60 * 1000,
  limit: 5,
  standardHeaders: 'draft-8',
  legacyHeaders: false,
  message: { error: 'Upload limit reached. Please wait before starting another separation.' }
});

fs.mkdirSync(TMP_DIR, { recursive: true });
app.use(cors({
  origin(origin, callback) {
    if (!origin || ALLOWED_ORIGINS.includes('*') || ALLOWED_ORIGINS.includes(origin)) return callback(null, true);
    return callback(new Error('This website is not allowed to access the STEM API.'));
  },
  methods: ['GET', 'POST', 'OPTIONS'],
  allowedHeaders: ['Content-Type', 'Authorization']
}));
app.use(express.json({ limit: '1mb' }));
app.use('/api', apiLimiter);
app.use(express.static(path.join(__dirname, 'public')));

const upload = multer({
  dest: TMP_DIR,
  limits: { fileSize: MAX_UPLOAD_MB * 1024 * 1024 },
  fileFilter: (_req, file, callback) => {
    const ext = path.extname(file.originalname).toLowerCase();
    if (!AUDIO_EXTENSIONS.has(ext) && ext !== '.zip') {
      return callback(new Error('Upload one audio file or a ZIP containing audio tracks.'));
    }
    callback(null, true);
  }
});

const resultUpload = multer({ dest: TMP_DIR, limits: { fileSize: Number(process.env.MAX_RESULT_MB || 2048) * 1024 * 1024 } });
const asyncRoute = fn => (req, res, next) => Promise.resolve(fn(req, res, next)).catch(next);
const safeName = name => path.basename(name).replace(/[^a-z0-9._-]/gi, '_').slice(0, 150) || 'audio';
const WORKER_TOKEN = process.env.STEM_WORKER_TOKEN || '';

// Protect worker-only endpoints with a shared bearer token. Never accept requests
// when the secret is unset, and compare equal-length buffers in constant time.
function requireWorker(req, res, next) {
  if (!WORKER_TOKEN) {
    return res.status(503).json({ error: 'The worker is not configured on this API.' });
  }
  const authorization = String(req.get('authorization') || '');
  const match = authorization.match(/^Bearer\s+(.+)$/i);
  if (!match) return res.status(401).json({ error: 'Worker authorization is required.' });
  const supplied = Buffer.from(match[1]);
  const expected = Buffer.from(WORKER_TOKEN);
  if (supplied.length !== expected.length || !timingSafeEqual(supplied, expected)) {
    return res.status(401).json({ error: 'Worker authorization failed.' });
  }
  return next();
}
const publicJob = job => ({
  id: job.id,
  name: job.original_name,
  status: job.status,
  progress: job.progress,
  message: job.message,
  createdAt: job.created_at,
  outputFormat: job.output_format,
  results: job.status === 'completed' ? job.result_manifest?.files || [] : [],
  studioAssets: job.status === 'completed' ? job.result_manifest?.studioAssets || [] : [],
  studioReport: job.status === 'completed' ? job.result_manifest?.studioReport || null : null,
  downloadUrl: job.status === 'completed' ? '/api/jobs/' + job.id + '/download' : null,
  processor: job.processor || 'legacy'
});

async function updateJob(id, fields) {
  const allowed = [
    'status', 'progress', 'message', 'result_key', 'result_manifest',
    'error', 'attempt_count', 'completed_at'
  ];
  const entries = Object.entries(fields).filter(([key]) => allowed.includes(key));
  if (!entries.length) return;
  const values = [id];
  const sets = entries.map(([key, value], index) => {
    values.push(value);
    return key + ' = $' + (index + 2);
  });
  sets.push('updated_at = NOW()');
  await pool.query('UPDATE public.stem_jobs SET ' + sets.join(', ') + ' WHERE id = $1', values);
}

// Wake the free GitHub-hosted CPU worker immediately after a successful upload.
// GITHUB_ACTIONS_TOKEN is a fine-grained token with Actions: write on demtaiwo1-eng/Stem.
async function dispatchFreeWorker(jobId) {
  const token = process.env.GITHUB_ACTIONS_TOKEN;
  if (!token) {
    console.warn('GITHUB_ACTIONS_TOKEN is not configured; job will be picked up by the five-minute queue schedule.', jobId);
    return { dispatched: false, reason: 'scheduled-fallback' };
  }
  const repository = process.env.GITHUB_ACTIONS_REPOSITORY || 'demtaiwo1-eng/Stem';
  const workflow = process.env.GITHUB_ACTIONS_WORKFLOW || 'stem-free-cpu-worker.yml';
  const ref = process.env.GITHUB_ACTIONS_REF || 'main';
  try {
    const response = await fetch(`https://api.github.com/repos/${repository}/actions/workflows/${workflow}/dispatches`, {
      method: 'POST',
      headers: {
        Accept: 'application/vnd.github+json',
        Authorization: 'Bearer ' + token,
        'X-GitHub-Api-Version': '2022-11-28',
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ ref })
    });
    if (!response.ok) {
      const detail = (await response.text()).slice(0, 500);
      console.error('Could not dispatch the free STEM worker:', response.status, detail);
      return { dispatched: false, reason: 'dispatch-failed' };
    }
    console.log('Dispatched free STEM CPU worker for queued upload', jobId);
    return { dispatched: true };
  } catch (error) {
    console.error('Free STEM worker dispatch request failed:', error.message);
    return { dispatched: false, reason: 'dispatch-failed' };
  }
}

async function uploadFile(key, filePath, contentType) {
  const uploader = new Upload({
    client: s3,
    params: {
      Bucket: BUCKET,
      Key: key,
      Body: fs.createReadStream(filePath),
      ContentType: contentType || 'application/octet-stream'
    },
    queueSize: 4,
    partSize: 8 * 1024 * 1024,
    leavePartsOnError: false
  });
  await uploader.done();
}

async function getObjectStream(key) {
  const result = await s3.send(new GetObjectCommand({ Bucket: BUCKET, Key: key }));
  if (!result.Body) throw new Error('The private storage object is empty.');
  return result;
}







// Processing now runs through the open-source local Demucs worker or an optional free cloud worker. The API stores job state and results only.









app.get('/health', asyncRoute(async (_req, res) => {
  await pool.query('SELECT 1');
  const heartbeat = await pool.query("SELECT EXISTS (SELECT 1 FROM public.stem_worker_heartbeats WHERE last_seen_at > NOW() - INTERVAL '35 minutes') AS online");
  const storageProbeKey = 'health-checks/' + randomUUID() + '.txt';
  await s3.send(new PutObjectCommand({ Bucket: BUCKET, Key: storageProbeKey, Body: 'STEM storage connection check', ContentType: 'text/plain' }));
  await s3.send(new DeleteObjectCommand({ Bucket: BUCKET, Key: storageProbeKey }));
  res.json({ ok: Boolean(process.env.AWS_ENDPOINT_URL_S3 && process.env.AWS_ACCESS_KEY_ID && process.env.AWS_SECRET_ACCESS_KEY), service: 'STEM Audio Workbench', version: '4.0.0', database: 'connected', objectStorage: true, processing: PROCESSOR_MODE, workerConfigured: Boolean(WORKER_TOKEN), workerOnline: Boolean(heartbeat.rows[0]?.online), release: RELEASE, bucket: BUCKET });
}));

app.get('/api/capabilities', (_req, res) => res.json({
  engine: 'Open-source Demucs', model: MODEL, providers: ['github-actions-cpu'], processorMode: PROCESSOR_MODE,
  sources: ['vocals', 'drums', 'bass', 'other', 'guitar', 'piano'], formats: ['wav', 'mp3'],
  maxUploadMB: MAX_UPLOAD_MB, zipUploads: true, maxZipTracks: MAX_ZIP_TRACKS,
  maxZipUnpackedMB: MAX_ZIP_UNPACKED_MB, persistentJobs: true, objectStorage: 'Neon Object Storage',
  note: 'Remote processing uses an on-demand GitHub-hosted CPU runner. Jobs may queue while free runner capacity is unavailable; processing is slower than GPU processing.'
}));

app.post('/api/jobs/local', asyncRoute(async (req, res) => {
  const id = randomUUID();
  const originalName = safeName(String(req.body?.name || 'audio.wav'));
  const outputFormat = req.body?.outputFormat === 'mp3' ? 'mp3' : 'wav';
  const sourceType = req.body?.sourceType === 'zip' ? 'zip' : 'audio';
  const sizeBytes = Math.max(0, Number(req.body?.sizeBytes || 0));
  if (!sizeBytes || sizeBytes > MAX_UPLOAD_MB * 1024 * 1024) return res.status(400).json({ error: 'The selected file is empty or exceeds the upload limit.' });
  await pool.query(
    "INSERT INTO public.stem_jobs (id, original_name, status, progress, message, input_key, model, output_format, input_size_bytes, input_content_type, source_type, processor) VALUES ($1,$2,'queued',3,'Job saved. Waiting for a free Demucs processor…','',$3,$4,$5,$6,$7,'local-demucs')",
    [id, originalName, MODEL, outputFormat, sizeBytes, String(req.body?.contentType || 'application/octet-stream'), sourceType]
  );
  res.status(202).json({ id, status: 'queued', statusUrl: '/api/jobs/' + id, processor: 'local-demucs' });
}));

// Backwards-compatible upload endpoint. It stores jobs but never invokes a paid processor.
app.post('/api/jobs', studioAuth, uploadLimiter, upload.single('audio'), asyncRoute(async (req, res) => {
  if (!req.file) return res.status(400).json({ error: 'Choose an audio file or ZIP package first.' });
  const id = randomUUID(), originalName = safeName(req.file.originalname);
  const ext = path.extname(originalName).toLowerCase() || '.audio';
  const inputKey = 'uploads/' + id + '/original' + ext;
  const outputFormat = req.body.outputFormat === 'mp3' ? 'mp3' : 'wav';
  try {
    await uploadFile(inputKey, req.file.path, req.file.mimetype || 'application/octet-stream');
    await pool.query(
      "INSERT INTO public.stem_jobs (id, owner_id, original_name, status, progress, message, input_key, model, output_format, input_size_bytes, input_content_type, source_type, processor) VALUES ($1,$2,$3,'queued',3,'Upload saved. Waiting for the GitHub Actions Demucs worker…',$4,$5,$6,$7,$8,$9,'cloud-demucs')",
      [id, req.stemUser.id, originalName, inputKey, MODEL, outputFormat, req.file.size, req.file.mimetype || 'application/octet-stream', ext === '.zip' ? 'zip' : 'audio']
    );
  } finally { await fs.promises.rm(req.file.path, { force: true }).catch(() => {}); }
  // The source is safely stored and the queued job is committed before waking the worker.
  const worker = await dispatchFreeWorker(id);
  res.status(202).json({
    id, status: 'queued', statusUrl: '/api/jobs/' + id, processor: 'cloud-demucs',
    workerDispatched: worker.dispatched,
    message: worker.dispatched
      ? 'Upload complete. The free CPU separation worker has been started.'
      : 'Upload complete. Your job is queued and will be picked up by the automatic worker schedule.'
  });
}));

app.get('/api/jobs', studioAuth, asyncRoute(async (req, res) => {
  const result = await pool.query(
    'SELECT id, original_name, status, progress, message, created_at, completed_at FROM public.stem_jobs WHERE owner_id=$1 ORDER BY created_at DESC LIMIT 100',
    [req.stemUser.id]
  );
  res.json({ jobs: result.rows.map(job => ({ id: job.id, name: job.original_name, status: job.status, progress: job.progress, message: job.message, createdAt: job.created_at, completedAt: job.completed_at })) });
}));
app.get('/api/jobs/:id', ownedJob, asyncRoute(async (req, res) => {
  const result = await pool.query('SELECT * FROM public.stem_jobs WHERE id = $1', [req.params.id]);
  const job = result.rows[0];
  if (!job) return res.status(404).json({ error: 'Job not found.' });
  res.json(publicJob(job));
}));

async function persistResultArchive(job, archivePath, processorName) {
  const workDir = path.join(DATA_DIR, 'result-' + job.id + '-' + randomUUID());
  await fs.promises.mkdir(workDir, { recursive: true });
  try {
    const directory = await unzipper.Open.file(archivePath);
    const isStemEntry = entry => /_(vocals|drums|bass|guitar|piano|other)\.(wav|mp3)$/i.test(entry.path);
    const entries = directory.files.filter(entry => entry.type === 'File' && AUDIO_EXTENSIONS.has(path.extname(entry.path).toLowerCase()) && isStemEntry(entry));
    const extraAudioEntries = directory.files.filter(entry => entry.type === 'File' && AUDIO_EXTENSIONS.has(path.extname(entry.path).toLowerCase()) && !isStemEntry(entry));
    const reportEntry = directory.files.find(entry => entry.type === 'File' && /(^|\/)studio-session-report\.json$/i.test(entry.path));
    if (!entries.length || entries.length > 120) throw new Error('The result archive has no valid stems or contains too many files.');
    const archiveKey = 'results/' + job.id + '/stem-results.zip';
    await uploadFile(archiveKey, archivePath, 'application/zip');
    const manifestFiles = [];
    for (let index = 0; index < entries.length; index += 1) {
      const entry = entries[index];
      const safeParts = entry.path.split('/').filter(part => part && part !== '.' && part !== '..').map(safeName);
      const relativeName = safeParts.join('/');
      const localPath = path.join(workDir, String(index).padStart(3, '0') + '-' + safeName(path.basename(relativeName)));
      await pipeline(entry.stream(), fs.createWriteStream(localPath));
      const objectKey = 'results/' + job.id + '/' + relativeName;
      const contentType = path.extname(relativeName).toLowerCase() === '.mp3' ? 'audio/mpeg' : 'audio/wav';
      await uploadFile(objectKey, localPath, contentType);
      const stat = await fs.promises.stat(localPath);
      const stemBase = path.parse(relativeName).name;
      const stemMatch = stemBase.match(/_(vocals|drums|bass|guitar|piano|other)$/i);
      manifestFiles.push({
        track: safeParts.length > 1 ? safeParts.slice(0, -1).join('/') : (stemMatch ? stemBase.slice(0, -stemMatch[0].length) : null),
        stem: stemMatch ? stemMatch[1].toLowerCase() : stemBase,
        fileName: relativeName, objectKey, sizeBytes: stat.size, contentType
      });
    }
    // Do not mark a job complete unless every input track has all six usable stem entries.
    const stemsByTrack = new Map();
    for (const file of manifestFiles) {
      if (!EXPECTED_STEMS.has(file.stem)) throw new Error('The result archive contains an unrecognised stem: ' + file.stem);
      const trackName = file.track || 'Main recording';
      if (!stemsByTrack.has(trackName)) stemsByTrack.set(trackName, new Set());
      const trackStems = stemsByTrack.get(trackName);
      if (trackStems.has(file.stem)) throw new Error('The result archive contains a duplicate ' + file.stem + ' stem for ' + trackName + '.');
      trackStems.add(file.stem);
    }
    for (const [trackName, trackStems] of stemsByTrack) {
      const missing = [...EXPECTED_STEMS].filter(stem => !trackStems.has(stem));
      if (missing.length) throw new Error('The result archive is incomplete for ' + trackName + '. Missing: ' + missing.join(', '));
    }
    const files = await Promise.all(manifestFiles.map(async file => ({
      ...file, downloadUrl: await getSignedUrl(s3, new GetObjectCommand({ Bucket: BUCKET, Key: file.objectKey }), { expiresIn: 60 * 60 })
    })));
    let studioReport = null;
    if (reportEntry) {
      const reportPath = path.join(workDir, "studio-session-report.json");
      await pipeline(reportEntry.stream(), fs.createWriteStream(reportPath));
      try { studioReport = JSON.parse(await fs.promises.readFile(reportPath, "utf8")); }
      catch (error) { throw new Error("The studio-session QC report is malformed: " + error.message); }
    }
    const studioAssets = [];
    for (let index = 0; index < extraAudioEntries.length; index += 1) {
      const entry = extraAudioEntries[index];
      const safeParts = entry.path.split('/').filter(part => part && part !== '.' && part !== '..').map(safeName);
      const relativeName = safeParts.join('/');
      const localPath = path.join(workDir, "studio-" + String(index).padStart(3, "0") + "-" + safeName(path.basename(relativeName)));
      await pipeline(entry.stream(), fs.createWriteStream(localPath));
      const objectKey = "results/" + job.id + "/" + relativeName;
      const contentType = path.extname(relativeName).toLowerCase() === ".mp3" ? "audio/mpeg" : "audio/wav";
      await uploadFile(objectKey, localPath, contentType);
      const stat = await fs.promises.stat(localPath);
      studioAssets.push({
        fileName: relativeName, objectKey, sizeBytes: stat.size, contentType,
        downloadUrl: await getSignedUrl(s3, new GetObjectCommand({ Bucket: BUCKET, Key: objectKey }), { expiresIn: 60 * 60 })
      });
    }
    await updateJob(job.id, {
      status: 'completed', progress: 100, message: 'Your stems are ready. Processed with open-source Demucs on a GitHub-hosted CPU runner.',
      result_key: archiveKey, result_manifest: { model: job.model || MODEL, processor: processorName, outputFormat: job.output_format || 'wav', files, studioAssets, studioReport }, completed_at: new Date()
    });
    return files.length;
  } finally {
    await fs.promises.rm(workDir, { recursive: true, force: true }).catch(() => {});
  }
}

app.post('/api/jobs/:id/local-result', resultUpload.single('archive'), asyncRoute(async (req, res) => {
  const jobResult = await pool.query('SELECT * FROM public.stem_jobs WHERE id = $1', [req.params.id]);
  const job = jobResult.rows[0];
  if (!job) return res.status(404).json({ error: 'Job not found.' });
  if (job.processor !== 'local-demucs') return res.status(403).json({ error: 'This job is not assigned to the local processor.' });
  if (!req.file) return res.status(400).json({ error: 'The processor did not return a result archive.' });
  if (job.status === 'completed') return res.status(409).json({ error: 'This job already has completed results.' });
  try {
    const count = await persistResultArchive(job, req.file.path, 'local-demucs');
    res.json({ id: job.id, status: 'completed', results: count });
  } finally {
    await fs.promises.rm(req.file.path, { force: true }).catch(() => {});
  }
}));

app.get('/api/worker/jobs/next', requireWorker, asyncRoute(async (_req, res) => {
  await pool.query("INSERT INTO public.stem_worker_heartbeats (worker_id, last_seen_at) VALUES ('github-actions-cpu', NOW()) ON CONFLICT (worker_id) DO UPDATE SET last_seen_at=NOW()");
  await pool.query(
    "UPDATE public.stem_jobs SET status='queued', progress=3, message='Worker lease expired; returned to queue.', updated_at=NOW() WHERE status='processing' AND processor IN ('cloud-demucs','oracle-demucs') AND updated_at < NOW() - INTERVAL '5 hours' AND attempt_count < 3"
  );
  await pool.query(
    "UPDATE public.stem_jobs SET status='failed', progress=100, message='The free worker could not finish this job after three attempts.', error='Worker lease expired three times.', updated_at=NOW() WHERE status='processing' AND processor IN ('cloud-demucs','oracle-demucs') AND updated_at < NOW() - INTERVAL '5 hours' AND attempt_count >= 3"
  );
  const claimed = await pool.query(
    "UPDATE public.stem_jobs AS job SET status='processing', progress=8, message='Accepted by the GitHub Actions CPU worker.', attempt_count=job.attempt_count+1, updated_at=NOW() FROM (SELECT id FROM public.stem_jobs WHERE status='queued' AND processor IN ('cloud-demucs','oracle-demucs') AND input_key <> '' ORDER BY created_at ASC LIMIT 1 FOR UPDATE SKIP LOCKED) AS candidate WHERE job.id=candidate.id RETURNING job.id, job.original_name, job.input_key, job.model, job.output_format, job.source_type, job.input_size_bytes"
  );
  if (!claimed.rows.length) return res.status(204).end();
  const job = claimed.rows[0];
  const inputUrl = await getSignedUrl(s3, new GetObjectCommand({ Bucket: BUCKET, Key: job.input_key }), { expiresIn: 60 * 60 });
  res.json({ id: job.id, name: job.original_name, model: job.model || MODEL, outputFormat: job.output_format || 'wav', sourceType: job.source_type || 'audio', inputSizeBytes: Number(job.input_size_bytes || 0), inputUrl });
}));

app.post('/api/worker/heartbeat', requireWorker, asyncRoute(async (_req, res) => {
  await pool.query("INSERT INTO public.stem_worker_heartbeats (worker_id, last_seen_at) VALUES ('github-actions-cpu', NOW()) ON CONFLICT (worker_id) DO UPDATE SET last_seen_at=NOW()");
  res.json({ ok: true });
}));

app.post('/api/worker/jobs/:id/progress', requireWorker, asyncRoute(async (req, res) => {
  await pool.query("INSERT INTO public.stem_worker_heartbeats (worker_id, last_seen_at) VALUES ('github-actions-cpu', NOW()) ON CONFLICT (worker_id) DO UPDATE SET last_seen_at=NOW()");
  const progress = Math.max(8, Math.min(90, Number(req.body?.progress || 10)));
  const message = String(req.body?.message || 'Demucs is processing this job.').slice(0, 240);
  const result = await pool.query(
    "UPDATE public.stem_jobs SET progress=$2, message=$3, updated_at=NOW() WHERE id=$1 AND status='processing' AND processor IN ('cloud-demucs','oracle-demucs') RETURNING id",
    [req.params.id, progress, message]
  );
  if (!result.rowCount) return res.status(409).json({ error: 'The job is no longer assigned to this worker.' });
  res.json({ ok: true });
}));

app.post('/api/worker/jobs/:id/result', requireWorker, resultUpload.single('archive'), asyncRoute(async (req, res) => {
  const jobResult = await pool.query('SELECT * FROM public.stem_jobs WHERE id = $1', [req.params.id]);
  const job = jobResult.rows[0];
  if (!job) return res.status(404).json({ error: 'Job not found.' });
  if (!['cloud-demucs', 'oracle-demucs'].includes(job.processor) || job.status !== 'processing') return res.status(409).json({ error: 'This job is not currently assigned to the GitHub Actions CPU worker.' });
  if (!req.file) return res.status(400).json({ error: 'The worker did not return a result archive.' });
  try {
    const count = await persistResultArchive(job, req.file.path, 'github-actions-demucs');
    res.json({ id: job.id, status: 'completed', results: count });
  } finally {
    await fs.promises.rm(req.file.path, { force: true }).catch(() => {});
  }
}));

app.post('/api/worker/jobs/:id/fail', requireWorker, asyncRoute(async (req, res) => {
  const message = String(req.body?.error || 'The GitHub Actions CPU worker could not process this audio.').slice(0, 1000);
  const result = await pool.query(
    "UPDATE public.stem_jobs SET status='failed', progress=100, message='Processing failed on the free CPU worker.', error=$2, updated_at=NOW() WHERE id=$1 AND status='processing' AND processor IN ('cloud-demucs','oracle-demucs') RETURNING id",
    [req.params.id, message]
  );
  if (!result.rowCount) return res.status(409).json({ error: 'The job is no longer assigned to this worker.' });
  res.json({ id: req.params.id, status: 'failed' });
}));

app.get('/api/jobs/:id/results', ownedJob, asyncRoute(async (req, res) => {
  const result = await pool.query('SELECT status, result_manifest FROM public.stem_jobs WHERE id = $1', [req.params.id]);
  const job = result.rows[0];
  if (!job) return res.status(404).json({ error: 'Job not found.' });
  if (job.status !== 'completed' || !job.result_manifest) return res.status(409).json({ error: 'Results are not ready.' });
  const files = await Promise.all((job.result_manifest.files || []).map(async file => ({
    ...file,
    streamUrl: await getSignedUrl(s3, new GetObjectCommand({ Bucket: BUCKET, Key: file.objectKey }), { expiresIn: 900 })
  })));
  const studioAssets = await Promise.all((job.result_manifest.studioAssets || []).map(async file => ({
    ...file,
    streamUrl: await getSignedUrl(s3, new GetObjectCommand({ Bucket: BUCKET, Key: file.objectKey }), { expiresIn: 900 })
  })));
  res.json({ ...job.result_manifest, files, studioAssets });
}));

app.get('/api/jobs/:id/stems/:index', ownedJob, asyncRoute(async (req, res) => {
  const result = await pool.query('SELECT status, result_manifest FROM public.stem_jobs WHERE id = $1', [req.params.id]);
  const job = result.rows[0];
  if (!job || job.status !== 'completed' || !job.result_manifest) return res.status(404).json({ error: 'Stem is not ready.' });
  const index = Number(req.params.index);
  const files = job.result_manifest.files || [];
  if (!Number.isInteger(index) || index < 0 || index >= files.length) return res.status(404).json({ error: 'Stem not found.' });
  const file = files[index];
  const key = String(file.objectKey || '');
  if (!key.startsWith('results/' + req.params.id + '/')) return res.status(404).json({ error: 'Stem not found.' });
  const range = String(req.get('range') || '');
  if (range && !/^bytes=\d*-\d*$/.test(range)) return res.status(416).end();
  const command = new GetObjectCommand({ Bucket: BUCKET, Key: key, ...(range ? { Range: range } : {}) });
  const object = await s3.send(command);
  const fileName = safeName(path.basename(file.fileName || 'stem.wav'));
  res.status(range ? 206 : 200);
  res.setHeader('Content-Type', file.contentType || 'audio/wav');
  res.setHeader('Content-Disposition', (req.query.download === '1' ? 'attachment' : 'inline') + '; filename="' + fileName + '"');
  res.setHeader('Accept-Ranges', 'bytes');
  res.setHeader('Cache-Control', 'private, no-store');
  if (object.ContentLength != null) res.setHeader('Content-Length', String(object.ContentLength));
  if (object.ContentRange) res.setHeader('Content-Range', object.ContentRange);
  await pipeline(object.Body, res);
}));

app.get('/api/jobs/:id/studio-assets/:index', ownedJob, asyncRoute(async (req, res) => {
  const result = await pool.query('SELECT status, result_manifest FROM public.stem_jobs WHERE id = $1', [req.params.id]);
  const job = result.rows[0];
  if (!job || job.status !== 'completed' || !job.result_manifest) return res.status(404).json({ error: 'Studio asset is not ready.' });
  const index = Number(req.params.index);
  const files = job.result_manifest.studioAssets || [];
  if (!Number.isInteger(index) || index < 0 || index >= files.length) return res.status(404).json({ error: 'Studio asset not found.' });
  const file = files[index];
  const key = String(file.objectKey || '');
  if (!key.startsWith('results/' + req.params.id + '/')) return res.status(404).json({ error: 'Studio asset not found.' });
  const range = String(req.get('range') || '');
  if (range && !/^bytes=\d*-\d*$/.test(range)) return res.status(416).end();
  const object = await s3.send(new GetObjectCommand({ Bucket: BUCKET, Key: key, ...(range ? { Range: range } : {}) }));
  const fileName = safeName(path.basename(file.fileName || 'studio-vocal.wav'));
  res.status(range ? 206 : 200);
  res.setHeader('Content-Type', file.contentType || 'audio/wav');
  res.setHeader('Content-Disposition', (req.query.download === '1' ? 'attachment' : 'inline') + '; filename="' + fileName + '"');
  res.setHeader('Accept-Ranges', 'bytes');
  res.setHeader('Cache-Control', 'private, no-store');
  if (object.ContentLength != null) res.setHeader('Content-Length', String(object.ContentLength));
  if (object.ContentRange) res.setHeader('Content-Range', object.ContentRange);
  await pipeline(object.Body, res);
}));

app.get('/api/jobs/:id/download', ownedJob, asyncRoute(async (req, res) => {
  const result = await pool.query(
    'SELECT original_name, status, result_manifest, result_key FROM public.stem_jobs WHERE id = $1',
    [req.params.id]
  );
  const job = result.rows[0];
  if (!job || job.status !== 'completed') return res.status(404).json({ error: 'Result is not ready.' });

  const archiveName = 'STEM-' + safeName(job.original_name).replace(/\\.[^.]+$/, '') + '-stems.zip';
  const range = String(req.get('range') || '');
  if (range && !/^bytes=\d*-\d*$/.test(range)) return res.status(416).end();

  // Prefer the complete ZIP produced and uploaded by the worker. It was built
  // with Python's ZIP writer, avoiding a long re-archive operation per download.
  if (job.result_key) {
    const storedArchive = await s3.send(new GetObjectCommand({
      Bucket: BUCKET,
      Key: job.result_key,
      ...(range ? { Range: range } : {})
    }));
    res.status(range ? 206 : 200);
    res.setHeader('Content-Type', 'application/zip');
    res.setHeader('Content-Disposition', 'attachment; filename="' + archiveName + '"');
    res.setHeader('Cache-Control', 'private, no-store');
    res.setHeader('Accept-Ranges', 'bytes');
    if (storedArchive.ContentLength != null) res.setHeader('Content-Length', String(storedArchive.ContentLength));
    if (storedArchive.ContentRange) res.setHeader('Content-Range', storedArchive.ContentRange);
    await pipeline(storedArchive.Body, res);
    return;
  }

  // Older completed jobs without a worker archive can be rebuilt from stems.
  const manifestFiles = Array.isArray(job.result_manifest?.files) ? job.result_manifest.files : [];
  if (!manifestFiles.length) return res.status(404).json({ error: 'No downloadable stems were found.' });

  const archivePath = path.join(TMP_DIR, 'download-' + randomUUID() + '.zip');
  const output = fs.createWriteStream(archivePath, { flags: 'wx' });
  const zip = archiver('zip', { zlib: { level: 0 } });
  const archiveFinished = new Promise((resolve, reject) => {
    output.once('close', resolve);
    output.once('error', reject);
    zip.once('error', reject);
    zip.on('warning', reject);
  });

  try {
    zip.pipe(output);
    const usedNames = new Set();
    for (const file of manifestFiles) {
      const key = String(file.objectKey || '');
      if (!key.startsWith('results/' + req.params.id + '/')) throw new Error('A stem object does not belong to this job.');
      const relativeName = String(file.fileName || path.basename(key))
        .replace(/\\\\/g, '/')
        .split('/')
        .filter(part => part && part !== '.' && part !== '..')
        .map(part => safeName(part))
        .join('/') || 'stem.wav';
      let entryName = relativeName;
      if (usedNames.has(entryName)) {
        const ext = path.posix.extname(entryName);
        const base = ext ? entryName.slice(0, -ext.length) : entryName;
        let suffix = 2;
        while (usedNames.has(base + '-' + suffix + ext)) suffix += 1;
        entryName = base + '-' + suffix + ext;
      }
      usedNames.add(entryName);
      const storedStem = await getObjectStream(key);
      if (!storedStem.Body) throw new Error('A stored stem is empty: ' + entryName);
      zip.append(storedStem.Body, { name: entryName });
    }
    await zip.finalize();
    await archiveFinished;
    const stat = await fs.promises.stat(archivePath);
    if (!stat.size) throw new Error('The generated ZIP archive is empty.');
    res.setHeader('Content-Type', 'application/zip');
    res.setHeader('Content-Disposition', 'attachment; filename="' + archiveName + '"');
    res.setHeader('Content-Length', String(stat.size));
    res.setHeader('Cache-Control', 'private, no-store');
    await pipeline(fs.createReadStream(archivePath), res);
  } finally {
    zip.destroy();
    await fs.promises.rm(archivePath, { force: true }).catch(() => {});
  }
}));


// Private studio projects: PostgreSQL metadata + private S3-compatible audio objects.
// Authentication uses opaque bearer sessions; project queries are always owner-scoped.
const studioUpload = multer({ dest: TMP_DIR, limits: { fileSize: MAX_UPLOAD_MB * 1024 * 1024, files: 40 } });
const sha256 = value => createHash('sha256').update(String(value)).digest('hex');
function ownedJob(req, res, next) {
  studioAuth(req, res, () => {
    pool.query('SELECT id FROM public.stem_jobs WHERE id=$1 AND owner_id=$2', [req.params.id, req.stemUser.id])
      .then(result => {
        if (!result.rows[0]) return res.status(404).json({ error: 'Separation job not found in this account.' });
        next();
      }).catch(next);
  });
}
function studioAuth(req, res, next) {
  const token = String(req.get('authorization') || '').replace(/^Bearer\\s+/i, '');
  if (!token || token.length < 32) return res.status(401).json({ error: 'Sign in to your STEM test account to access saved projects.' });
  pool.query("SELECT u.id, u.username FROM public.stem_users u JOIN public.stem_sessions s ON s.user_id=u.id WHERE s.token_hash=$1 AND s.expires_at>NOW()", [sha256(token)])
    .then(result => {
      if (!result.rows[0]) return res.status(401).json({ error: 'Your STEM session expired. Please sign in again.' });
      req.stemUser = result.rows[0]; next();
    }).catch(next);
}
app.post('/api/auth/login', asyncRoute(async (req, res) => {
  const username = String(req.body?.username || '').trim();
  const password = String(req.body?.password || '');
  if (!username || !password) return res.status(400).json({ error: 'Enter your username and password.' });
  const result = await pool.query('SELECT id, username, password_salt, password_hash FROM public.stem_users WHERE lower(username)=lower($1)', [username]);
  const user = result.rows[0];
  if (!user) return res.status(401).json({ error: 'Incorrect username or password.' });
  const supplied = scryptSync(password, user.password_salt, 64);
  const expected = Buffer.from(user.password_hash, 'hex');
  if (supplied.length !== expected.length || !timingSafeEqual(supplied, expected)) return res.status(401).json({ error: 'Incorrect username or password.' });
  const token = randomBytes(32).toString('base64url');
  await pool.query('INSERT INTO public.stem_sessions (user_id, token_hash, expires_at) VALUES ($1,$2,NOW()+INTERVAL \'7 days\')', [user.id, sha256(token)]);
  res.json({ token, user: { username: user.username }, expiresIn: 604800 });
}));
app.post('/api/auth/logout', studioAuth, asyncRoute(async (req, res) => {
  const token = String(req.get('authorization') || '').replace(/^Bearer\\s+/i, '');
  await pool.query('DELETE FROM public.stem_sessions WHERE token_hash=$1', [sha256(token)]);
  res.json({ ok: true });
}));
app.get('/api/studio/projects', studioAuth, asyncRoute(async (req, res) => {
  const result = await pool.query('SELECT id, name, created_at, updated_at, metadata FROM public.stem_projects WHERE owner_id=$1 ORDER BY updated_at DESC LIMIT 100', [req.stemUser.id]);
  res.json({ projects: result.rows.map(row => ({ id: row.id, name: row.name, createdAt: row.created_at, updatedAt: row.updated_at, trackCount: Array.isArray(row.metadata?.tracks) ? row.metadata.tracks.length : 0 })) });
}));
app.post('/api/studio/projects', studioAuth, studioUpload.array('assets', 40), asyncRoute(async (req, res) => {
  const requestedId = String(req.body?.projectId || '');
  const id = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(requestedId) ? requestedId : randomUUID();
  const name = String(req.body?.name || 'Untitled session').trim().slice(0, 80) || 'Untitled session';
  let metadata;
  try { metadata = JSON.parse(String(req.body?.metadata || '{}')); }
  catch (_) { return res.status(400).json({ error: 'Project settings are not valid JSON.' }); }
  if (!metadata || typeof metadata !== 'object' || !Array.isArray(metadata.tracks)) return res.status(400).json({ error: 'Project track settings are missing.' });
  const files = req.files || [];
  if (!files.length || files.length !== metadata.tracks.length) return res.status(400).json({ error: 'Every project track must include its audio file. Nothing was saved.' });
  const client = await pool.connect();
  const uploadedKeys = [];
  try {
    const assets = [];
    for (let i=0;i<files.length;i++) {
      const file=files[i];
      const key='studio-projects/'+req.stemUser.id+'/'+id+'/'+String(i).padStart(3,'0')+'-'+safeName(file.originalname);
      await uploadFile(key,file.path,file.mimetype||'application/octet-stream');
      uploadedKeys.push(key);
      assets.push({ key, fileName:safeName(file.originalname), contentType:file.mimetype||'application/octet-stream', sizeBytes:file.size, trackIndex:i });
    }
    await client.query('BEGIN');
    await client.query('INSERT INTO public.stem_projects (id, owner_id, name, metadata) VALUES ($1,$2,$3,$4) ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, metadata=EXCLUDED.metadata, updated_at=NOW() WHERE public.stem_projects.owner_id=EXCLUDED.owner_id', [id,req.stemUser.id,name,{...metadata,assets}]);
    await client.query('DELETE FROM public.stem_project_assets WHERE project_id=$1 AND owner_id=$2',[id,req.stemUser.id]);
    for (const asset of assets) await client.query('INSERT INTO public.stem_project_assets (project_id, owner_id, object_key, file_name, content_type, size_bytes, track_index) VALUES ($1,$2,$3,$4,$5,$6,$7)',[id,req.stemUser.id,asset.key,asset.fileName,asset.contentType,asset.sizeBytes,asset.trackIndex]);
    await client.query('COMMIT');
    res.status(201).json({ id, name, trackCount: assets.length, savedAt: new Date().toISOString() });
  } catch (error) {
    await client.query('ROLLBACK').catch(()=>{});
    await Promise.all(uploadedKeys.map(key=>s3.send(new DeleteObjectCommand({Bucket:BUCKET,Key:key})).catch(()=>{})));
    throw error;
  } finally {
    client.release();
    await Promise.all(files.map(file=>fs.promises.rm(file.path,{force:true}).catch(()=>{})));
  }
}));
app.get('/api/studio/projects/:id', studioAuth, asyncRoute(async (req,res) => {
  const result=await pool.query('SELECT id,name,metadata,created_at,updated_at FROM public.stem_projects WHERE id=$1 AND owner_id=$2',[req.params.id,req.stemUser.id]);
  const project=result.rows[0];
  if(!project)return res.status(404).json({error:'Saved project not found.'});
  const assets=await pool.query('SELECT object_key,file_name,content_type,size_bytes,track_index FROM public.stem_project_assets WHERE project_id=$1 AND owner_id=$2 ORDER BY track_index',[project.id,req.stemUser.id]);
  const signed=await Promise.all(assets.rows.map(async a=>({...a,downloadUrl:await getSignedUrl(s3,new GetObjectCommand({Bucket:BUCKET,Key:a.object_key}),{expiresIn:900})})));
  res.json({id:project.id,name:project.name,metadata:project.metadata,assets:signed,createdAt:project.created_at,updatedAt:project.updated_at});
}));
app.delete('/api/studio/projects/:id', studioAuth, asyncRoute(async (req,res) => {
  const assets=await pool.query('SELECT object_key FROM public.stem_project_assets WHERE project_id=$1 AND owner_id=$2',[req.params.id,req.stemUser.id]);
  const removed=await pool.query('DELETE FROM public.stem_projects WHERE id=$1 AND owner_id=$2 RETURNING id',[req.params.id,req.stemUser.id]);
  if(!removed.rowCount)return res.status(404).json({error:'Saved project not found.'});
  await Promise.all(assets.rows.map(a=>s3.send(new DeleteObjectCommand({Bucket:BUCKET,Key:a.object_key})).catch(error=>console.error('Project asset cleanup failed:',error.message))));
  res.json({ok:true});
}));

app.use((err, _req, res, _next) => {
  console.error('STEM API error:', err.message);
  // A browser may cancel or time out a large download. Do not try to write a
  // JSON error after headers have been sent or after the socket has closed.
  if (res.headersSent || res.destroyed) {
    if (!res.destroyed) res.destroy(err);
    return;
  }
  const status = err instanceof multer.MulterError ? 413 : (err.status || 400);
  res.status(status).json({ error: err.message || 'Request failed.' });
});

async function start() {
  const missing = ['DATABASE_URL', 'AWS_ENDPOINT_URL_S3', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY']
    .filter(key => !process.env[key]);
  if (missing.length) {
    console.warn('STEM API is not ready for processing. Missing server settings:', missing.join(', '));
  }
  if (!process.env.DATABASE_URL) throw new Error('DATABASE_URL is required.');
  await pool.query('SELECT 1');
  await pool.query(`CREATE TABLE IF NOT EXISTS public.stem_jobs (
    id UUID PRIMARY KEY,
    original_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued','processing','completed','failed')),
    progress SMALLINT NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    message TEXT NOT NULL DEFAULT '',
    input_key TEXT NOT NULL,
    result_key TEXT,
    source_duration_seconds DOUBLE PRECISION,
    model TEXT NOT NULL DEFAULT 'htdemucs_6s',
    result_manifest JSONB,
    error TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    fal_request_id TEXT,
    fal_status_url TEXT,
    fal_response_url TEXT,
    processor TEXT NOT NULL DEFAULT 'legacy',
    output_format TEXT NOT NULL DEFAULT 'wav',
    input_size_bytes BIGINT,
    input_content_type TEXT,
    source_type TEXT NOT NULL DEFAULT 'audio'
  )`);
  await pool.query('ALTER TABLE public.stem_jobs ADD COLUMN IF NOT EXISTS parent_job_id UUID REFERENCES public.stem_jobs(id) ON DELETE CASCADE');
  await pool.query("ALTER TABLE public.stem_jobs ADD COLUMN IF NOT EXISTS processor TEXT NOT NULL DEFAULT 'legacy'");
  await pool.query("UPDATE public.stem_jobs SET status = 'failed', progress = 100, message = 'This older job used the retired hosted processor. Submit it again using free Demucs processing.', error = COALESCE(error, 'Previous hosted processor is no longer active.'), updated_at = NOW() WHERE processor = 'legacy' AND status IN ('queued','processing')");
  await pool.query('CREATE INDEX IF NOT EXISTS stem_jobs_parent_job_idx ON public.stem_jobs (parent_job_id) WHERE parent_job_id IS NOT NULL');
  await pool.query('CREATE INDEX IF NOT EXISTS stem_jobs_status_created_idx ON public.stem_jobs (status, created_at)');
  await pool.query(`CREATE TABLE IF NOT EXISTS public.stem_users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(), username TEXT NOT NULL UNIQUE,
    password_salt TEXT NOT NULL, password_hash TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
  )`);
  await pool.query(`CREATE TABLE IF NOT EXISTS public.stem_sessions (
    id BIGSERIAL PRIMARY KEY, user_id UUID NOT NULL REFERENCES public.stem_users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE, expires_at TIMESTAMPTZ NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
  )`);
  await pool.query('CREATE INDEX IF NOT EXISTS stem_sessions_expiry_idx ON public.stem_sessions (expires_at)');
  await pool.query('ALTER TABLE public.stem_jobs ADD COLUMN IF NOT EXISTS owner_id UUID REFERENCES public.stem_users(id) ON DELETE SET NULL');
  await pool.query(`CREATE TABLE IF NOT EXISTS public.stem_projects (
    id UUID PRIMARY KEY, owner_id UUID NOT NULL REFERENCES public.stem_users(id) ON DELETE CASCADE,
    name TEXT NOT NULL, metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
  )`);
  await pool.query(`CREATE TABLE IF NOT EXISTS public.stem_project_assets (
    id BIGSERIAL PRIMARY KEY, project_id UUID NOT NULL REFERENCES public.stem_projects(id) ON DELETE CASCADE,
    owner_id UUID NOT NULL REFERENCES public.stem_users(id) ON DELETE CASCADE,
    object_key TEXT NOT NULL UNIQUE, file_name TEXT NOT NULL, content_type TEXT NOT NULL,
    size_bytes BIGINT NOT NULL, track_index INTEGER NOT NULL
  )`);
  // Seed the requested disposable test account; password is stored only as a salted scrypt hash.
  const testUser = process.env.STEM_TEST_USERNAME || 'Abcdefghij';
  const testPass = process.env.STEM_TEST_PASSWORD || '1234567890';
  const testSalt = randomBytes(16).toString('hex');
  const testHash = scryptSync(testPass, testSalt, 64).toString('hex');
  await pool.query(`INSERT INTO public.stem_users (username,password_salt,password_hash) VALUES ($1,$2,$3)
    ON CONFLICT (username) DO NOTHING`, [testUser,testSalt,testHash]);
  await pool.query('CREATE TABLE IF NOT EXISTS public.stem_worker_heartbeats (worker_id TEXT PRIMARY KEY, last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW())');
  app.listen(PORT, '0.0.0.0', () => { console.log('STEM free Demucs API listening on ' + PORT); });

}

start().catch(error => {
  console.error('Could not start STEM server:', error.message);
  process.exit(1);
});
