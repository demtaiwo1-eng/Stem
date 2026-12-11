import { createClient } from "npm:@supabase/supabase-js@2";
import { createRemoteJWKSet, jwtVerify } from "npm:jose@5";
import { zipSync } from "npm:fflate@0.8.2";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL")!;
const SERVICE = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;
const BUCKET = "stem-audio-private";
const ALLOWED_ORIGINS = new Set([
  "https://demtaiwo1-eng.github.io",
  "https://stem-studio-web.onrender.com",
]);
const isAllowedOrigin = (req: Request) => ALLOWED_ORIGINS.has(req.headers.get("origin") || "");
const db = createClient(SUPABASE_URL, SERVICE, { auth: { persistSession: false, autoRefreshToken: false } });
const jwks = createRemoteJWKSet(new URL("https://token.actions.githubusercontent.com/.well-known/jwks"));
const PUBLIC_KEY = "sb_publishable_g87GblqXdWCxKLbxkI6i6w_Tn_En2sR";
const authClient = createClient(SUPABASE_URL, PUBLIC_KEY, { auth: { persistSession: false, autoRefreshToken: false } });
async function createStorageIdentity() {
  const email = "stem-upload-" + crypto.randomUUID() + "@example.com";
  const bytes = crypto.getRandomValues(new Uint8Array(36));
  const password = [...bytes].map((x:number)=>x.toString(16).padStart(2,"0")).join("");
  const { data: created, error: createError } = await db.auth.admin.createUser({ email, password, email_confirm: true, user_metadata: { stem_storage_session: true } });
  if (createError || !created?.user) throw createError || new Error("Could not create a temporary storage identity.");
  const { data: signedIn, error: signInError } = await authClient.auth.signInWithPassword({ email, password });
  if (signInError || !signedIn?.session?.access_token) {
    await db.auth.admin.deleteUser(created.user.id);
    throw signInError || new Error("Could not issue a temporary storage access token.");
  }
  return { userId: created.user.id, accessToken: signedIn.session.access_token };
}
async function deleteStorageIdentity(userId: string | null | undefined) {
  if (!userId) return;
  const { error } = await db.auth.admin.deleteUser(userId);
  if (error) console.error("Temporary STEM storage identity cleanup failed", error.message);
}


const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, apikey, content-type, x-client-info",
  "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
  "Access-Control-Expose-Headers": "Content-Disposition, Content-Length",
  "Vary": "Origin",
};
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { ...cors, "Content-Type": "application/json", "Cache-Control": "no-store" } });
const fail = (message: string, status = 400) => json({ error: message }, status);
const sha = async (s: string) => {
  const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join("");
};
const safe = (s: string) => s.split(/[\/]/).pop()!.replace(/[^a-z0-9._-]/gi, "_").slice(0, 150) || "audio";
const readJson = async (req: Request) => { try { return await req.json(); } catch { return {}; } };

async function auth(req: Request) {
  const token = (req.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
  if (token.length < 32) return null;
  const { data } = await db.from("stem_sessions").select("user_id, expires_at, stem_users(username)").eq("token_hash", await sha(token)).gt("expires_at", new Date().toISOString()).maybeSingle();
  if (!data) return null;
  return { token, userId: data.user_id as string, username: (data.stem_users as any)?.username || "STEM user" };
}
async function worker(req: Request) {
  const token = (req.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
  if (!token) return false;
  try {
    const { payload } = await jwtVerify(token, jwks, { issuer: "https://token.actions.githubusercontent.com", audience: "stem-worker" });
    return payload.repository === "demtaiwo1-eng/Stem" &&
      payload.ref === "refs/heads/main" &&
      payload.repository_owner === "demtaiwo1-eng" &&
      String(payload.workflow_ref || "").includes(".github/workflows/stem-free-cpu-worker.yml@refs/heads/main");
  } catch { return false; }
}
async function signedDownload(key: string, expiresIn = 3600) {
  const { data, error } = await db.storage.from(BUCKET).createSignedUrl(key, expiresIn);
  if (error) throw error;
  return data.signedUrl;
}
async function triggerImmediateWorker(): Promise<{ triggered: boolean; reason?: string; status?: number; detail?: string }> {
  const token = Deno.env.get("GITHUB_WORKFLOW_TOKEN") || "";
  if (!token) {
    console.error("STEM_WORKER_DISPATCH", JSON.stringify({ triggered:false, reason:"missing_dispatch_secret" }));
    return { triggered: false, reason: "missing_dispatch_secret" };
  }
  try {
    const response = await fetch("https://api.github.com/repos/demtaiwo1-eng/Stem/actions/workflows/stem-free-cpu-worker.yml/dispatches", {
      method: "POST",
      headers: {
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ ref: "main" }),
    });
    if (response.status !== 204) {
      const detail = (await response.text()).slice(0, 500);
      const result = { triggered: false, reason: "dispatch_rejected", status: response.status, detail };
      console.error("STEM_WORKER_DISPATCH", JSON.stringify(result));
      return result;
    }
    const result = { triggered: true, status: 204 };
    console.log("STEM_WORKER_DISPATCH", JSON.stringify(result));
    return result;
  } catch (error) {
    const result = { triggered: false, reason: "network_error", detail: String(error).slice(0, 300) };
    console.error("STEM_WORKER_DISPATCH", JSON.stringify(result));
    return result;
  }
}
async function signedUpload(key: string, contentType: string) {
  const { data, error } = await db.storage.from(BUCKET).createSignedUploadUrl(key, { upsert: false });
  if (error) throw error;
  return { path: key, token: data.token, bucket: BUCKET, contentType };
}

async function resolveSunoAudio(rawUrl: string) {
  let supplied: URL;
  try { supplied = new URL(rawUrl); } catch { throw new Error("Paste a complete Suno song or share link."); }
  if (supplied.protocol !== "https:" || !["suno.com", "www.suno.com"].includes(supplied.hostname.toLowerCase()) || supplied.username || supplied.password) {
    throw new Error("For safety, STEM accepts HTTPS links from suno.com only.");
  }
  let songId = "";
  const direct = supplied.pathname.match(/^\/song\/([0-9a-f-]{36})\/?$/i);
  if (direct) songId = direct[1];
  else if (/^\/s\/[A-Za-z0-9_-]+\/?$/.test(supplied.pathname)) {
    const page = await fetch(supplied.toString(), { redirect: "follow", headers: { "User-Agent": "Mozilla/5.0 STEM-Audio-Workbench/1.0" } });
    if (!page.ok) throw new Error("Suno could not open that share link. Check that the song is public and try its full song URL.");
    const resolved = new URL(page.url);
    if (!["suno.com", "www.suno.com"].includes(resolved.hostname.toLowerCase())) throw new Error("That Suno share link redirected outside Suno and was rejected.");
    songId = resolved.pathname.match(/^\/song\/([0-9a-f-]{36})\/?$/i)?.[1] || "";
  }
  if (!songId) throw new Error("Use an individual Suno song link (/song/…) or a share link (/s/…). Private, removed, Hook, playlist and profile links are not supported.");
  const media = await fetch("https://cdn1.suno.ai/" + songId + ".mp3", { redirect: "follow", headers: { "User-Agent": "Mozilla/5.0 STEM-Audio-Workbench/1.0" } });
  if (!media.ok) throw new Error("Suno did not provide a downloadable audio file for this song. Use Suno's official Download option, then upload the file here.");
  const mediaUrl = new URL(media.url);
  if (mediaUrl.hostname.toLowerCase() !== "cdn1.suno.ai") throw new Error("The audio source redirected to an untrusted host and was rejected.");
  const contentType = (media.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  const declaredSize = Number(media.headers.get("content-length") || 0);
  if (declaredSize > 50 * 1024 * 1024) throw new Error("This Suno audio is larger than STEM's 50 MB import limit.");
  if (contentType && !contentType.startsWith("audio/") && contentType !== "application/octet-stream") throw new Error("Suno returned a webpage instead of an audio file.");
  const audio = new Uint8Array(await media.arrayBuffer());
  if (!audio.length || audio.length > 50 * 1024 * 1024) throw new Error("The Suno audio is empty or exceeds STEM's 50 MB import limit.");
  const isMp3 = (audio.length >= 3 && audio[0] === 0x49 && audio[1] === 0x44 && audio[2] === 0x33) ||
    (audio.length >= 2 && audio[0] === 0xff && (audio[1] & 0xe0) === 0xe0);
  if (!isMp3) throw new Error("The accessible Suno file was not a valid MP3 audio stream.");
  return { songId, audio, size: audio.length };
}

Deno.serve(async (req: Request) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  const u = new URL(req.url);
  const p = u.pathname.replace(/^.*\/stem-api(?=\/|$)/, "") || "/";
  try {
    if (p === "/health" || p === "/api/health") {
      const { error } = await db.from("stem_jobs").select("id", { head: true, count: "exact" });
      if (error) throw error;
      const { data: beat } = await db.from("stem_worker_heartbeats").select("last_seen_at").eq("worker_id","github-actions-cpu").maybeSingle();
      const workerOnline = !!beat && (Date.now() - new Date(beat.last_seen_at).getTime()) < 35*60*1000;
      return json({ ok: true, objectStorage: true, workerConfigured: true, workerOnline, service: "STEM Supabase API", database: "connected", storage: BUCKET, processing: "github-actions-cpu" });    }

    if (p === "/api/auth/login" && req.method === "POST") {
      const body = await readJson(req);
      const username = String(body.username || "").trim();
      const password = String(body.password || "");
      if (!username || !password || password.length > 256) return fail("Enter your username and password.");
      const { data: user } = await db.from("stem_users").select("id,username,password_salt,password_hash").ilike("username", username).maybeSingle();
      if (!user) return fail("Incorrect username or password.", 401);
      const [scheme, rounds, salt64] = String(user.password_salt).split("$");
      if (scheme !== "pbkdf2-sha256" || Number(rounds) !== 310000) return fail("This account needs a secure password reset before sign-in.", 401);
      const salt = Uint8Array.from(atob(salt64), c => c.charCodeAt(0));
      const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(password), "PBKDF2", false, ["deriveBits"]);
      const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", salt, iterations: 310000, hash: "SHA-256" }, key, 256);
      const actual = btoa(String.fromCharCode(...new Uint8Array(bits)));
      if (actual !== user.password_hash) return fail("Incorrect username or password.", 401);
      const tokenBytes = crypto.getRandomValues(new Uint8Array(32));
      const token = btoa(String.fromCharCode(...tokenBytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
      const { error } = await db.from("stem_sessions").insert({ user_id: user.id, token_hash: await sha(token), expires_at: new Date(Date.now() + 7 * 86400000).toISOString() });
      if (error) throw error;
      return json({ token, user: { username: user.username }, expiresIn: 604800 });
    }

    if (p === "/api/auth/logout" && req.method === "POST") {
      const a = await auth(req); if (!a) return fail("Your STEM session expired. Please sign in again.", 401);
      const { error } = await db.from("stem_sessions").delete().eq("token_hash", await sha(a.token));
      if (error) throw error;
      return json({ ok: true });
    }

    if (p.startsWith("/api/studio/projects")) {
      const a = await auth(req); if (!a) return fail("Sign in to your STEM account to access saved projects.", 401);
      if (p === "/api/studio/projects/upload-url" && req.method === "POST") {
        const b = await readJson(req);
        const projectId = String(b.projectId || crypto.randomUUID());
        const { data: existingProject, error: projectCheckError } = await db.from("stem_projects").select("id,owner_id").eq("id",projectId).maybeSingle();
        if (projectCheckError) throw projectCheckError;
        if (existingProject && existingProject.owner_id !== a.userId) return fail("This project belongs to another STEM account.",403);
        if (!existingProject) {
          const { error: placeholderError } = await db.from("stem_projects").insert({id:projectId,owner_id:a.userId,name:"Untitled session",metadata:{}});
          if (placeholderError) throw placeholderError;
        }
        const index = Math.max(0, Number(b.index || 0));
        const key = "studio-projects/" + a.userId + "/" + projectId + "/" + crypto.randomUUID() + "-" + String(index).padStart(3, "0") + "-" + safe(String(b.fileName || "audio.wav"));
        const identity = await createStorageIdentity();
        const { error: sessionError } = await db.from("stem_upload_sessions").insert({owner_id:a.userId,project_id:projectId,object_key:key,auth_user_id:identity.userId});
        if (sessionError) { await deleteStorageIdentity(identity.userId); throw sessionError; }
        return json({bucket:BUCKET,path:key,accessToken:identity.accessToken,contentType:String(b.contentType||"audio/wav")});
      }
      const assetAbort=p.match(/^\/api\/studio\/projects\/asset-abort$/);
      if(assetAbort&&req.method==="POST"){
        const b=await readJson(req);const objectKey=String(b.path||"");
        const {data:session,error}=await db.from("stem_upload_sessions").select("auth_user_id").eq("object_key",objectKey).eq("owner_id",a.userId).maybeSingle();
        if(error)throw error;if(!session)return json({ok:true});
        await db.storage.from(BUCKET).remove([objectKey]);
        await db.from("stem_upload_sessions").delete().eq("object_key",objectKey).eq("owner_id",a.userId);
        await deleteStorageIdentity(session.auth_user_id);
        return json({ok:true});
      }
      const assetUploaded=p.match(/^\/api\/studio\/projects\/asset-uploaded$/);
      if(assetUploaded&&req.method==="POST"){
        const b=await readJson(req);const objectKey=String(b.path||"");
        const {data:session,error}=await db.from("stem_upload_sessions").select("auth_user_id,project_id").eq("object_key",objectKey).eq("owner_id",a.userId).maybeSingle();
        if(error)throw error;if(!session)return fail("Upload session not found.",404);
        const folder=objectKey.slice(0,objectKey.lastIndexOf("/"));const fileName=objectKey.split("/").pop();
        const {data:stored,error:listError}=await db.storage.from(BUCKET).list(folder);
        if(listError)throw listError;if(!(stored||[]).some((x:any)=>x.name===fileName))return fail("The project audio has not finished uploading.",409);
        await db.from("stem_upload_sessions").delete().eq("object_key",objectKey).eq("owner_id",a.userId);
        await deleteStorageIdentity(session.auth_user_id);
        return json({ok:true});
      }
      if (p === "/api/studio/projects" && req.method === "GET") {
        const { data, error } = await db.from("stem_projects").select("id,name,created_at,updated_at,metadata").eq("owner_id", a.userId).order("updated_at", { ascending: false }).limit(100);
        if (error) throw error;
        return json({ projects: (data || []).map(x => ({ id:x.id, name:x.name, createdAt:x.created_at, updatedAt:x.updated_at, trackCount:Array.isArray(x.metadata?.tracks)?x.metadata.tracks.length:0 })) });
      }
      if (p === "/api/studio/projects" && req.method === "POST") {
        const b = await readJson(req);
        const id = String(b.projectId || crypto.randomUUID());
        const name = String(b.name || "Untitled session").slice(0,80);
        const metadata = b.metadata;
        const assets = Array.isArray(b.assets) ? b.assets : [];
        if (!metadata || !Array.isArray(metadata.tracks) || assets.length !== metadata.tracks.length || !assets.length) return fail("Every project track must have a matching uploaded audio asset.");
        const rows = assets.map((x:any,i:number)=>({ project_id:id, owner_id:a.userId, object_key:String(x.path), file_name:safe(String(x.fileName)), content_type:String(x.contentType||"audio/wav"), size_bytes:Number(x.sizeBytes||0), track_index:i }));
        if (rows.some((x:any)=>!x.object_key.startsWith("studio-projects/"+a.userId+"/"+id+"/"))) return fail("A project audio object is outside this account's private folder.",403);
        const { data: existingObjects } = await db.storage.from(BUCKET).list("studio-projects/"+a.userId+"/"+id);
        const storedNames = new Set((existingObjects||[]).map((x:any)=>"studio-projects/"+a.userId+"/"+id+"/"+x.name));
        if (rows.some((x:any)=>!storedNames.has(x.object_key))) return fail("One or more project audio files have not finished uploading.",409);
        const { data: oldAssets } = await db.from("stem_project_assets").select("object_key").eq("project_id",id).eq("owner_id",a.userId);
        const { error: pe } = await db.from("stem_projects").upsert({ id, owner_id:a.userId, name, metadata:{...metadata,assets:rows.map((x:any)=>({key:x.object_key,fileName:x.file_name,contentType:x.content_type,sizeBytes:x.size_bytes,trackIndex:x.track_index}))}, updated_at:new Date().toISOString() }, { onConflict:"id" });
        if (pe) throw pe;
        await db.from("stem_project_assets").delete().eq("project_id",id).eq("owner_id",a.userId);
        const { error: ae } = await db.from("stem_project_assets").insert(rows);
        if (ae) throw ae;
        const newKeys = new Set(rows.map((x:any)=>x.object_key));
        const obsolete = (oldAssets||[]).map((x:any)=>x.object_key).filter((key:string)=>!newKeys.has(key));
        if (obsolete.length) await db.storage.from(BUCKET).remove(obsolete);
        const { data: sessions } = await db.from("stem_upload_sessions").delete().eq("project_id",id).eq("owner_id",a.userId).select("auth_user_id");
        await Promise.all((sessions||[]).map((x:any)=>deleteStorageIdentity(x.auth_user_id)));
        return json({ id, name, trackCount:rows.length, savedAt:new Date().toISOString() },201);
      }
      const match = p.match(/^\/api\/studio\/projects\/([0-9a-f-]{36})$/i);
      if (match && req.method === "DELETE") {
        const {data:project,error}=await db.from("stem_projects").select("id,owner_id").eq("id",match[1]).eq("owner_id",a.userId).maybeSingle();
        if(error)throw error;if(!project)return fail("Saved project not found.",404);
        const {data:assets}=await db.from("stem_project_assets").select("object_key").eq("project_id",match[1]).eq("owner_id",a.userId);
        const {data:sessions}=await db.from("stem_upload_sessions").delete().eq("project_id",match[1]).eq("owner_id",a.userId).select("auth_user_id");
        const keys=(assets||[]).map((x:any)=>x.object_key);
        if(keys.length)await db.storage.from(BUCKET).remove(keys);
        await db.from("stem_projects").delete().eq("id",match[1]).eq("owner_id",a.userId);
        await Promise.all((sessions||[]).map((x:any)=>deleteStorageIdentity(x.auth_user_id)));
        return json({ok:true});
      }
      if (match && req.method === "GET") {
        const { data: project, error } = await db.from("stem_projects").select("*").eq("id",match[1]).eq("owner_id",a.userId).maybeSingle();
        if (error) throw error; if (!project) return fail("Saved project not found.",404);
        const { data: assets, error: ae } = await db.from("stem_project_assets").select("*").eq("project_id",project.id).eq("owner_id",a.userId).order("track_index");
        if (ae) throw ae;
        const signed = await Promise.all((assets||[]).map(async x=>({...x,downloadUrl:await signedDownload(x.object_key,3600)})));
        return json({id:project.id,name:project.name,metadata:project.metadata,assets:signed,createdAt:project.created_at,updatedAt:project.updated_at});
      }
      return fail("Project route not found.",404);
    }

    if (p === "/api/jobs/upload-url" && req.method === "POST") {
      const a = await auth(req); if (!a) return fail("Sign in to your STEM account before uploading.", 401);
      if (!isAllowedOrigin(req)) return fail("Upload requests must come from the official STEM website.",403);
      const b = await readJson(req);
      const id = crypto.randomUUID();
      const name = safe(String(b.name || "audio.wav"));
      const ext = name.match(/\.[a-z0-9]+$/i)?.[0] || ".audio";
      const key = "uploads/" + id + "/original" + ext.toLowerCase();
      const size = Number(b.sizeBytes || 0);
      if (!Number.isFinite(size) || size <= 0 || size > 50 * 1024 * 1024) return fail("File must be between 1 byte and 50 MB.");
      const outputFormat = b.outputFormat==="mp3"?"mp3":"wav";
      const sourceType = b.sourceType==="zip"?"zip":"audio";
      const processor = b.processor==="studio-engineer" ? "studio-engineer" : "cloud-demucs";
      if (processor==="studio-engineer" && (sourceType!=="zip" || !/\.zip$/i.test(name))) return fail("Senior Engineer review requires a ZIP package.",400);
      const { error: je } = await db.from("stem_jobs").insert({id,owner_id:a.userId,original_name:name,status:"queued",progress:0,message:processor==="studio-engineer"?"Preparing your ZIP for Senior Engineer review…":"Preparing secure upload…",input_key:"",model:"htdemucs_6s",output_format:outputFormat,input_size_bytes:size,input_content_type:String(b.contentType||"application/octet-stream"),source_type:sourceType,processor});
      if (je) throw je;
      const identity = await createStorageIdentity();
      const { error: identityError } = await db.from("stem_jobs").update({upload_auth_user_id:identity.userId}).eq("id",id);
      if (identityError) { await deleteStorageIdentity(identity.userId); throw identityError; }
      const contentType = String(b.contentType||"application/octet-stream");
      try {
        const signed = await signedUpload(key, contentType);
        return json({id,name,key,sizeBytes:size,outputFormat,sourceType,upload:{...signed,accessToken:identity.accessToken}});
      } catch (error) {
        await deleteStorageIdentity(identity.userId);
        await db.from("stem_jobs").delete().eq("id",id).eq("owner_id",a.userId).eq("input_key","");
        throw error;
      }
    }
    if (p === "/api/jobs/import-suno" && req.method === "POST") {
      const a = await auth(req); if (!a) return fail("Sign in to your STEM account before importing a Suno song.", 401);
      if (!isAllowedOrigin(req)) return fail("Suno imports must come from the official STEM website.",403);
      const b = await readJson(req);
      if (b.confirmRights !== true) return fail("Confirm that you own this song or have permission to download and process it.",403);
      const imported = await resolveSunoAudio(String(b.url || ""));
      const id = crypto.randomUUID();
      const name = "Suno-" + imported.songId + ".mp3";
      const key = "uploads/" + id + "/original.mp3";
      const { error: uploadError } = await db.storage.from(BUCKET).upload(key, imported.audio, { contentType: "audio/mpeg", upsert: false });
      if (uploadError) throw uploadError;
      const { error: jobError } = await db.from("stem_jobs").insert({
        id, owner_id: a.userId, original_name: name, status: "queued", progress: 3,
        message: "Suno audio imported privately. Waiting for a free Demucs CPU worker…",
        input_key: key, model: "htdemucs_6s", output_format: b.outputFormat === "mp3" ? "mp3" : "wav",
        input_size_bytes: imported.size, input_content_type: "audio/mpeg", source_type: "audio", processor: "cloud-demucs"
      });
      if (jobError) {
        await db.storage.from(BUCKET).remove([key]);
        throw jobError;
      }
      const workerDispatch = await triggerImmediateWorker();
      const queueMessage = workerDispatch.triggered
        ? "Suno audio imported and saved privately. The free CPU separation worker has been started."
        : "Suno audio imported and saved privately. The queued job will be picked up by the scheduled free CPU worker.";
      return json({ id, status: "queued", statusUrl: "/api/jobs/" + id, processor: "cloud-demucs", workerDispatch, message: queueMessage }, 202);
    }
    if (p === "/api/jobs" && req.method === "GET") {
      const a = await auth(req); if (!a) return fail("Sign in to view your private separation library.", 401);
      const { data, error } = await db.from("stem_jobs").select("id,original_name,status,progress,message,created_at,completed_at,output_format").eq("owner_id",a.userId).order("created_at",{ascending:false}).limit(100);
      if (error) throw error;
      return json({jobs:(data||[]).map(x=>({id:x.id,name:x.original_name,status:x.status,progress:x.progress,message:x.message,createdAt:x.created_at,completedAt:x.completed_at,outputFormat:x.output_format}))});
    }
    if (p === "/api/jobs" && req.method === "POST") {
      const a = await auth(req); if (!a) return fail("Sign in to your STEM account before queuing this upload.", 401);
      const b = await readJson(req);
      if (!isAllowedOrigin(req)) return fail("Upload requests must come from the official STEM website.",403);
      const id = String(b.id||"");
      const expectedPrefix = "uploads/" + id + "/original";
      if (!id || !String(b.key||"").startsWith(expectedPrefix)) return fail("The upload path does not match this STEM job.",400);
      const { data: uploaded, error: listError } = await db.storage.from(BUCKET).list("uploads/" + id);
      if (listError || !(uploaded||[]).some((x:any)=>"uploads/"+id+"/"+x.name===b.key)) return fail("The audio upload is not yet complete in private storage.",409);
      const { data: existing } = await db.from("stem_jobs").select("id,owner_id,upload_auth_user_id,processor,source_type").eq("id",id).maybeSingle();
      if (!existing || existing.owner_id !== a.userId) return fail("Upload session not found in this account.",404);
      const { error } = await db.from("stem_jobs").update({status:"queued",progress:3,message:"Upload saved privately. Waiting for a free Demucs CPU worker…",input_key:b.key,upload_auth_user_id:null,original_name:safe(String(b.name||"audio.wav")),output_format:b.outputFormat==="mp3"?"mp3":"wav",input_size_bytes:Number(b.sizeBytes||0),input_content_type:String(b.contentType||"application/octet-stream"),source_type:existing.source_type||"audio",processor:existing.processor||"cloud-demucs"}).eq("id",id);
      if (error) throw error;
      await deleteStorageIdentity(existing.upload_auth_user_id);
      const workerDispatch = await triggerImmediateWorker();
      const queueMessage = workerDispatch.triggered
        ? "Upload complete. The free CPU separation worker has been started for your job."
        : "Upload complete. Your job is queued; the scheduled free CPU worker will pick it up. Immediate start is not configured.";
      return json({id,status:"queued",statusUrl:"/api/jobs/"+id,processor:"cloud-demucs",workerDispatch, message:queueMessage},202);
    }

    if (p.startsWith("/api/worker/")) {
      if (!(await worker(req))) return fail("GitHub Actions worker identity could not be verified.",401);
      if (p === "/api/worker/jobs/next" && req.method === "GET") {
        // Expire abandoned upload reservations without deleting job history.
        // The browser leaves input_key empty until the private upload is verified.
        // Six hours avoids interrupting unusually slow but active uploads.
        const uploadExpiry = new Date(Date.now() - 6 * 60 * 60 * 1000).toISOString();
        const { data: abandonedUploads, error: abandonedError } = await db
          .from("stem_jobs")
          .select("id,upload_auth_user_id")
          .eq("status", "queued")
          .eq("input_key", "")
          .lt("created_at", uploadExpiry)
          .limit(20);
        if (abandonedError) throw abandonedError;
        for (const pending of abandonedUploads || []) {
          const folder = "uploads/" + pending.id;
          const { data: partialObjects, error: listError } = await db.storage.from(BUCKET).list(folder);
          if (listError) throw listError;
          const partialKeys = (partialObjects || []).map((item: any) => folder + "/" + item.name);
          if (partialKeys.length) {
            const { error: removeError } = await db.storage.from(BUCKET).remove(partialKeys);
            if (removeError) throw removeError;
          }
          const { error: expireError } = await db.from("stem_jobs").update({
            status: "failed",
            progress: 100,
            message: "Upload expired before completion. Your audio was not queued; please upload it again.",
            error: "Upload reservation expired after six hours without a completed private-storage object.",
            upload_auth_user_id: null,
            updated_at: new Date().toISOString()
          }).eq("id", pending.id).eq("status", "queued").eq("input_key", "");
          if (expireError) throw expireError;
          await deleteStorageIdentity(pending.upload_auth_user_id);
          console.log("STEM_UPLOAD_EXPIRED", pending.id);
        }
        await db.from("stem_worker_heartbeats").upsert({worker_id:"github-actions-cpu",last_seen_at:new Date().toISOString()});
        const { data: jobs, error } = await db.from("stem_jobs").select("*").eq("status","queued").in("processor",["cloud-demucs","studio-engineer"]).neq("input_key","").order("created_at").limit(1);
        if (error) throw error;
        if (!jobs?.length) return new Response(null,{status:204,headers:cors});
        const job=jobs[0];
        const { error: ue } = await db.from("stem_jobs").update({status:"processing",progress:8,message:"Accepted by GitHub Actions CPU worker.",attempt_count:Number(job.attempt_count||0)+1,updated_at:new Date().toISOString()}).eq("id",job.id).eq("status","queued");
        if (ue) throw ue;
        await db.from("stem_worker_heartbeats").upsert({worker_id:"github-actions-cpu",last_seen_at:new Date().toISOString()});
        return json({id:job.id,name:job.original_name,model:job.model||"htdemucs_6s",outputFormat:job.output_format||"wav",sourceType:job.source_type||"audio",processor:job.processor||"cloud-demucs",inputSizeBytes:Number(job.input_size_bytes||0),inputUrl:await signedDownload(job.input_key,3600)});
      }
      if (p === "/api/worker/heartbeat" && req.method === "POST") {
        await db.from("stem_worker_heartbeats").upsert({worker_id:"github-actions-cpu",last_seen_at:new Date().toISOString()});
        return json({ok:true});
      }
      const progress = p.match(/^\/api\/worker\/jobs\/([0-9a-f-]{36})\/progress$/i);
      if (progress && req.method === "POST") {
        const b=await readJson(req); const {error}=await db.from("stem_jobs").update({progress:Math.max(8,Math.min(90,Number(b.progress||10))),message:String(b.message||"Demucs is processing this job.").slice(0,240),updated_at:new Date().toISOString()}).eq("id",progress[1]).eq("status","processing");
        if(error)throw error; return json({ok:true});
      }
      const resultUrl = p.match(/^\/api\/worker\/jobs\/([0-9a-f-]{36})\/result-upload-url$/i);
      if(resultUrl && req.method==="POST"){
        const b=await readJson(req); const name=safe(String(b.fileName||"result.zip"));
        const key="results/"+resultUrl[1]+"/"+crypto.randomUUID()+"-"+name;
        const {data:job,error}=await db.from("stem_jobs").select("worker_auth_user_id").eq("id",resultUrl[1]).eq("status","processing").maybeSingle();
        if(error)throw error;if(!job)return fail("Processing job not found.",404);
        await deleteStorageIdentity(job.worker_auth_user_id);
        const identity=await createStorageIdentity();
        const {error:ue}=await db.from("stem_jobs").update({worker_auth_user_id:identity.userId}).eq("id",resultUrl[1]).eq("status","processing");
        if(ue){await deleteStorageIdentity(identity.userId);throw ue;}
        return json({bucket:BUCKET,path:key,accessToken:identity.accessToken,contentType:String(b.contentType||"application/octet-stream"),key});
      }
      const complete = p.match(/^\/api\/worker\/jobs\/([0-9a-f-]{36})\/complete$/i);
      if(complete && req.method==="POST"){
        const b=await readJson(req); const files=Array.isArray(b.files)?b.files:[];
        if(!files.length) return fail("Worker returned no stem files.");
        const resultFiles=await Promise.all(files.map(async(x:any)=>({track:x.track||null,stem:x.stem,fileName:safe(String(x.fileName)),objectKey:String(x.key),sizeBytes:Number(x.sizeBytes||0),contentType:String(x.contentType||"audio/wav"),downloadUrl:await signedDownload(String(x.key),3600)})));
        const archiveKey=String(b.archiveKey||"");
        const manifest={model:b.model||"htdemucs_6s",processor:"github-actions-demucs",outputFormat:b.outputFormat||"wav",files:resultFiles,studioAssets:[],studioReport:b.studioReport||null};
        const {data:job}=await db.from("stem_jobs").select("worker_auth_user_id,processor").eq("id",complete[1]).maybeSingle();
        manifest.processor=job?.processor||"cloud-demucs";
        const completionMessage=manifest.processor==="studio-engineer"?"Senior Engineer review complete. Your ZIP session report and DAW handoff are ready.":"Your stems are ready. Processed on a GitHub-hosted CPU runner.";
        const {error}=await db.from("stem_jobs").update({status:"completed",progress:100,message:completionMessage,result_key:archiveKey||null,result_manifest:manifest,worker_auth_user_id:null,completed_at:new Date().toISOString(),updated_at:new Date().toISOString()}).eq("id",complete[1]).eq("status","processing");
        if(error)throw error; await deleteStorageIdentity(job?.worker_auth_user_id); return json({id:complete[1],status:"completed",results:resultFiles.length});
      }
      const failed=p.match(/^\/api\/worker\/jobs\/([0-9a-f-]{36})\/fail$/i);
      if(failed&&req.method==="POST"){
        const b=await readJson(req);const {data:job}=await db.from("stem_jobs").select("worker_auth_user_id").eq("id",failed[1]).maybeSingle();
        const {error}=await db.from("stem_jobs").update({status:"failed",progress:100,message:"Processing failed on the free CPU worker.",worker_auth_user_id:null,error:String(b.error||"Worker failed").slice(0,1000),updated_at:new Date().toISOString()}).eq("id",failed[1]).eq("status","processing");
        if(error)throw error;await deleteStorageIdentity(job?.worker_auth_user_id);return json({id:failed[1],status:"failed"});
      }
      return fail("Worker route not found.",404);
    }

    const abortUpload=p.match(/^\/api\/jobs\/([0-9a-f-]{36})\/abort$/i);
    if(abortUpload&&req.method==="POST"){
      const a = await auth(req); if (!a) return fail("Sign in to cancel this upload.",401);
      if(!isAllowedOrigin(req))return fail("Upload cancellation must come from the official STEM website.",403);
      const {data:job,error}=await db.from("stem_jobs").select("input_key,status,upload_auth_user_id,owner_id").eq("id",abortUpload[1]).maybeSingle();
      if(error)throw error;if(!job || job.owner_id !== a.userId)return fail("Separation job not found in this account.",404);
      if(job.input_key)return fail("This upload has already been queued and cannot be cancelled here.",409);
      const {data:objects}=await db.storage.from(BUCKET).list("uploads/"+abortUpload[1]);
      const keys=(objects||[]).map((x:any)=>"uploads/"+abortUpload[1]+"/"+x.name);
      if(keys.length)await db.storage.from(BUCKET).remove(keys);
      await db.from("stem_jobs").delete().eq("id",abortUpload[1]).eq("input_key","");
      await deleteStorageIdentity(job.upload_auth_user_id);
      return json({ok:true,removed:keys.length});
    }
    const cleanupJob=p.match(/^\/api\/jobs\/([0-9a-f-]{36})\/cleanup$/i);
    if(cleanupJob&&req.method==="POST"){
      const a = await auth(req); if (!a) return fail("Sign in to manage your saved separation.",401);
      if(!isAllowedOrigin(req))return fail("Job cleanup must come from the official STEM website.",403);
      const {data:job,error}=await db.from("stem_jobs").select("status,input_key,result_key,result_manifest,upload_auth_user_id,worker_auth_user_id,owner_id").eq("id",cleanupJob[1]).maybeSingle();
      if(error)throw error;if(!job || job.owner_id !== a.userId)return fail("Separation job not found in this account.",404);
      if(!["completed","failed"].includes(job.status))return fail("Only completed or failed jobs can be permanently cleaned up.",409);
      const keys=[job.input_key,job.result_key,...((job.result_manifest?.files||[]).map((x:any)=>x.objectKey))].filter((x:string)=>!!x);
      if(keys.length)await db.storage.from(BUCKET).remove([...new Set(keys)]);
      await db.from("stem_jobs").delete().eq("id",cleanupJob[1]);
      await deleteStorageIdentity(job.upload_auth_user_id);
      await deleteStorageIdentity(job.worker_auth_user_id);
      return json({ok:true,removed:keys.length});
    }
    const dispatchJob=p.match(/^\/api\/jobs\/([0-9a-f-]{36})\/dispatch$/i);
    if(dispatchJob && req.method==="POST"){
      const a = await auth(req); if (!a) return fail("Sign in to restart this separation job.",401);
      if(!isAllowedOrigin(req)) return fail("Worker dispatch must come from the official STEM website.",403);
      const {data:job,error}=await db.from("stem_jobs").select("id,status,owner_id,input_key").eq("id",dispatchJob[1]).eq("owner_id",a.userId).maybeSingle();
      if(error) throw error;
      if(!job) return fail("Separation job not found in this account.",404);
      if(job.status!=="queued" || !job.input_key) return fail("Only a queued job with an uploaded audio file can be restarted.",409);
      const workerDispatch=await triggerImmediateWorker();
      const message=workerDispatch.triggered
        ? "Worker dispatch accepted by GitHub. Waiting for the CPU runner to claim this job."
        : "Worker dispatch failed: "+String(workerDispatch.reason||"unknown")+" (HTTP "+String(workerDispatch.status||"n/a")+").";
      await db.from("stem_jobs").update({message,updated_at:new Date().toISOString()}).eq("id",job.id).eq("status","queued");
      return json({id:job.id,status:"queued",workerDispatch,message},workerDispatch.triggered?202:503);
    }

    const jobStatus=p.match(/^\/api\/jobs\/([0-9a-f-]{36})$/i);
    if(jobStatus&&req.method==="GET"){
      const a = await auth(req); if (!a) return fail("Sign in to view this saved separation.",401);
      const {data,error}=await db.from("stem_jobs").select("*").eq("id",jobStatus[1]).eq("owner_id",a.userId).maybeSingle();
      if(error)throw error;if(!data)return fail("Job not found in this account.",404);
      let liveMessage=data.message;
      if(data.status==="queued" && data.input_key && Date.now()-new Date(data.updated_at||data.created_at).getTime()>30000){
        const workerDispatch=await triggerImmediateWorker();
        liveMessage=workerDispatch.triggered
          ? "Worker dispatch accepted by GitHub. Waiting for the CPU runner to claim this job."
          : "Worker dispatch retry failed: "+String(workerDispatch.reason||"unknown")+" (HTTP "+String(workerDispatch.status||"n/a")+").";
        await db.from("stem_jobs").update({message:liveMessage,updated_at:new Date().toISOString()}).eq("id",data.id).eq("status","queued");
        data.message=liveMessage;
      }
      return json({id:data.id,name:data.original_name,status:data.status,progress:data.progress,message:liveMessage,createdAt:data.created_at,outputFormat:data.output_format,results:data.result_manifest?.files||[],studioAssets:data.result_manifest?.studioAssets||[],studioReport:data.result_manifest?.studioReport||null,downloadUrl:data.status==="completed"&&data.result_key?await signedDownload(data.result_key,3600):null,processor:data.processor});
    }
    const results=p.match(/^\/api\/jobs\/([0-9a-f-]{36})\/results$/i);
    if(results&&req.method==="GET"){
      const a = await auth(req); if (!a) return fail("Sign in to open your private separation results.",401);
      const {data,error}=await db.from("stem_jobs").select("status,result_manifest").eq("id",results[1]).eq("owner_id",a.userId).maybeSingle();
      if(error)throw error;if(!data||data.status!=="completed")return fail("Results are not ready for this account.",409);
      const m=data.result_manifest||{};
      const files=await Promise.all((m.files||[]).map(async(x:any)=>({...x,streamUrl:await signedDownload(x.objectKey,3600)})));
      return json({...m,files,studioAssets:[]});
    }
    const stemDownload=p.match(/^\/api\/jobs\/([0-9a-f-]{36})\/stems\/(\d+)$/i);
    if(stemDownload&&req.method==="GET"){
      const a=await auth(req);if(!a)return fail("Sign in to download your private stem.",401);
      const {data,error}=await db.from("stem_jobs").select("status,result_manifest").eq("id",stemDownload[1]).eq("owner_id",a.userId).maybeSingle();
      if(error)throw error;if(!data||data.status!=="completed")return fail("The stem is not ready for this account.",404);
      const files=Array.isArray(data.result_manifest?.files)?data.result_manifest.files:[];
      const index=Number(stemDownload[2]);
      if(!Number.isSafeInteger(index)||index<0||index>=files.length)return fail("Stem not found.",404);
      const file=files[index];const key=String(file.objectKey||"");
      if(!key.startsWith("results/"+stemDownload[1]+"/"))return fail("Stem not found.",404);
      const {data:audio,error:downloadError}=await db.storage.from(BUCKET).download(key);
      if(downloadError||!audio)return fail("The stored stem could not be downloaded.",404);
      const fileName=safe(String(file.fileName||String(file.stem||"stem")+".wav"));
      const contentType=fileName.toLowerCase().endsWith(".mp3")?"audio/mpeg":"audio/wav";
      return new Response(audio,{status:200,headers:{...cors,"Content-Type":contentType,"Content-Disposition":'attachment; filename="'+fileName+'"',"Content-Length":String(audio.size),"Cache-Control":"private, no-store"}});
    }
    const completeDownload=p.match(/^\/api\/jobs\/([0-9a-f-]{36})\/download$/i);
    if(completeDownload&&req.method==="GET"){
      const a=await auth(req);if(!a)return fail("Sign in to download your complete stem pack.",401);
      const {data,error}=await db.from("stem_jobs").select("status,result_key,result_manifest,original_name").eq("id",completeDownload[1]).eq("owner_id",a.userId).maybeSingle();
      if(error)throw error;if(!data||data.status!=="completed")return fail("The complete stem pack is not ready for this account.",404);
      let archive: Blob;
      if(data.result_key){
        const key=String(data.result_key);
        if(!key.startsWith("results/"+completeDownload[1]+"/"))return fail("The stored stem pack was not found.",404);
        const {data:stored,error:archiveError}=await db.storage.from(BUCKET).download(key);
        if(archiveError||!stored)return fail("The stored stem pack could not be downloaded.",404);
        archive=stored;
      }else{
        const files=Array.isArray(data.result_manifest?.files)?data.result_manifest.files:[];
        if(!files.length)return fail("No completed stem files are available to build this pack.",404);
        const entries:Record<string,Uint8Array>={};
        for(let index=0;index<files.length;index++){
          const item=files[index];
          const key=String(item.objectKey||"");
          if(!key.startsWith("results/"+completeDownload[1]+"/"))return fail("A stem file failed its private-storage validation.",409);
          const {data:audio,error:audioError}=await db.storage.from(BUCKET).download(key);
          if(audioError||!audio)return fail("A stem file could not be read from private storage.",404);
          const fallback=String(item.stem||"stem-"+(index+1));
          const fileName=safe(String(item.fileName||fallback+".wav"))||("stem-"+(index+1)+".wav");
          entries[fileName]=new Uint8Array(await audio.arrayBuffer());
        }
        const zipBytes = zipSync(entries,{level:6});
        const zipBuffer = new ArrayBuffer(zipBytes.byteLength);
        new Uint8Array(zipBuffer).set(zipBytes);
        archive = new Blob([zipBuffer],{type:"application/zip"});
      }
      const base=safe(String(data.original_name||"audio")).replace(/\.[^.]+$/,"");
      const fileName="STEM-"+base+"-stems.zip";
      return new Response(archive,{status:200,headers:{...cors,"Content-Type":"application/zip","Content-Disposition":'attachment; filename="'+fileName+'"',"Content-Length":String(archive.size),"Cache-Control":"private, no-store"}});
    }
    return fail("STEM API route not found.",404);
  } catch (e) {
    console.error("STEM API error",e);
    return fail(e instanceof Error ? e.message : "Unexpected STEM API error.",500);
  }
});