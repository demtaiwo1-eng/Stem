const STEM_SEPARATION_API=(window.STEM_API_BASE&&/^https:\/\//.test(window.STEM_API_BASE)?window.STEM_API_BASE:"https://stem-api-o0ij.onrender.com").replace(/\/$/,"");
const form=document.querySelector("#upload-form");
const fileInput=document.querySelector("#audio-file");
const selected=document.querySelector("#selected-file");
const button=document.querySelector("#submit-btn");
const jobPanel=document.querySelector("#job");
const drop=document.querySelector("#dropzone");
const transferPanel=document.querySelector("#upload-progress");
const transferBar=document.querySelector("#upload-progress-bar");
const transferPercent=document.querySelector("#upload-percent");
const transferStage=document.querySelector("#upload-stage");
const localBar=document.querySelector("#local-progress-bar");
const localPercent=document.querySelector("#local-percent");
let pollHandle=null;
let isStudioZip=false;
const studioConsole=document.querySelector("#studio-console");
function markStudio(stage,state,label){const card=document.querySelector(`[data-stage="${stage}"]`);if(!card)return;card.dataset.state=state;const status=card.querySelector("em");if(status)status.textContent=label;}
function updateStudioProgress(progress,status){if(!isStudioZip||!studioConsole)return;studioConsole.hidden=false;if(status==="completed"){["inspect","separate","vocals","qc","handoff"].forEach(s=>markStudio(s,"done","Complete"));markStudio("release","blocked","Engineer sign-off required");document.querySelector("#studio-gate").textContent="HOLD — REVIEW REQUIRED";return;}if(status==="failed"){markStudio("release","blocked","Processing failed");document.querySelector("#studio-gate").textContent="BLOCKED — FIX REQUIRED";return;}markStudio("inspect",progress>=18?"done":"active",progress>=18?"Complete":"Inspecting");markStudio("vocals",progress>=18?"done":"active",progress>=18?"Composite prepared":"Preparing vocal groups");markStudio("qc",progress>=18?"done":"active",progress>=18?"Report created":"Measuring source files");markStudio("separate",progress>=82?"done":progress>=20?"active":"Waiting",progress>=82?"Complete":progress>=20?"Separating stems":"Waiting");markStudio("handoff",progress>=82?"done":progress>=20?"active":"Waiting",progress>=82?"Manifest ready":"Preparing handoff");markStudio("release","blocked","Engineer sign-off required");}
async function renderStudioResults(id){
 if(!isStudioZip)return;
 const response=await fetch(STEM_SEPARATION_API+"/api/jobs/"+id+"/results");
 const data=await response.json();
 if(!response.ok)throw new Error(data.error||"Could not load the studio QC report.");
 const panel=document.querySelector("#studio-results");
 const assets=document.querySelector("#studio-assets");
 const issues=document.querySelector("#studio-issues");
 panel.hidden=false;assets.replaceChildren();issues.replaceChildren();
 (data.studioAssets||[]).forEach(asset=>{
   const link=document.createElement("a");link.href=asset.downloadUrl;link.target="_blank";link.rel="noopener noreferrer";
   link.textContent=asset.fileName.split("/").pop()+" · "+(asset.sizeBytes/1024/1024).toFixed(1)+" MB";
   assets.appendChild(link);
 });
 const report=data.studioReport;
 const queue=report&&Array.isArray(report.rework_queue)?report.rework_queue:[];
 if(!queue.length){const item=document.createElement("li");item.textContent="No automatic rework flags were recorded. Human listening and sign-off are still required.";issues.appendChild(item);}
 queue.forEach(issue=>{
   const item=document.createElement("li");const strong=document.createElement("strong");
   strong.textContent="["+String(issue.severity||"review").toUpperCase()+"] ";
   item.append(strong,document.createTextNode((issue.file||"Session")+": "+(issue.issue||"Review required")+" — "+(issue.action||"Inspect manually")));
   issues.appendChild(item);
 });
 const gate=report&&report.quality_gate?report.quality_gate.status:"HOLD_FOR_ENGINEER_REVIEW";
 document.querySelector("#studio-gate").textContent=gate==="HOLD_FOR_ENGINEER_REVIEW"?"HOLD — REVIEW REQUIRED":gate;
}
fileInput.addEventListener("change",()=>showFile(fileInput.files[0]));
function showFile(file){if(!file)return;isStudioZip=file.name.toLowerCase().endsWith(".zip");selected.hidden=false;selected.textContent=file.name+" · "+(file.size/1024/1024).toFixed(2)+" MB"+(isStudioZip?" · Studio session ZIP":"");if(studioConsole)studioConsole.hidden=!isStudioZip;}
["dragenter","dragover"].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.add("drag");}));
["dragleave","drop"].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.remove("drag");}));
drop.addEventListener("drop",ev=>{const f=ev.dataTransfer.files[0];if(f){fileInput.files=ev.dataTransfer.files;showFile(f);}});
form.addEventListener("submit",ev=>{
 ev.preventDefault();const file=fileInput.files[0];if(!file){alert("Choose an audio file first.");return;}
 button.disabled=true;button.textContent="Uploading audio…";jobPanel.hidden=true;transferPanel.hidden=false;
 if(isStudioZip){studioConsole.hidden=false;["inspect","separate","vocals","qc","mix"].forEach(s=>markStudio(s,"active","Queued"));document.querySelector("#studio-gate").textContent="SESSION QUEUED";}
 document.querySelector("#download-link").hidden=true;const sendButton=document.querySelector("#send-to-engineering");if(sendButton)sendButton.hidden=true;
 document.querySelector("#job-title").textContent="Preparing your stems";document.querySelector("#job-state").textContent="UPLOADING";setTransferProgress(0);
 localBar.style.width="100%";localPercent.textContent="Ready";transferStage.textContent="Uploading to STEM's free Demucs processor…";
 const xhr=new XMLHttpRequest();xhr.open("POST",STEM_SEPARATION_API+"/api/jobs");
 xhr.upload.onprogress=e=>{if(e.lengthComputable){const percent=Math.round(e.loaded/e.total*100);setTransferProgress(percent);transferStage.textContent=percent>=100?"Upload received — queuing separation…":"Secure transfer · "+percent+"%";}};
 xhr.onload=()=>{try{const data=JSON.parse(xhr.responseText||"{}");if(xhr.status<200||xhr.status>=300)throw new Error(data.error||"Could not queue separation.");transferPanel.hidden=true;jobPanel.hidden=false;setProgress(5);setMessage(data.message||"Upload complete. Waiting for the free Demucs worker…");poll(data.id);}catch(error){failUpload(error.message);}};
 xhr.onerror=()=>failUpload("Network error while uploading. Check your connection and try again.");
 const body=new FormData();body.append("audio",file,file.name);body.append("outputFormat",document.querySelector("#output-format")?.value||"wav");xhr.send(body);
});
function failUpload(message){transferStage.textContent=message;document.querySelector("#job-state").textContent="ERROR";button.disabled=false;button.textContent="Try again →";}
function setTransferProgress(n){const value=Math.max(0,Math.min(100,n));transferBar.style.width=value+"%";transferPercent.textContent=value+"%";}
function poll(id){window.STEM_CURRENT_COMPLETED_JOB=id;if(pollHandle)clearInterval(pollHandle);const check=async()=>{try{const r=await fetch(STEM_SEPARATION_API+"/api/jobs/"+id);const d=await r.json();if(!r.ok)throw new Error(d.error||"Could not read job status.");setProgress(d.progress||5);setMessage(d.message||d.status);updateStudioProgress(d.progress||5,d.status);document.querySelector("#job-state").textContent=d.status.toUpperCase();document.querySelector("#job-title").textContent=d.status==="completed"?"Your stem pack is ready":d.status==="failed"?"Processing needs attention":"Separating your audio";if(d.status==="completed"){clearInterval(pollHandle);const link=document.querySelector("#download-link");link.href=d.downloadUrl&&d.downloadUrl.startsWith("http")?d.downloadUrl:STEM_SEPARATION_API+(d.downloadUrl||("/api/jobs/"+id+"/download"));link.hidden=false;const sendButton=document.querySelector("#send-to-engineering");if(sendButton)sendButton.hidden=false;button.disabled=false;button.innerHTML='Separate another song <span>→</span>';if(isStudioZip)renderStudioResults(id).catch(error=>{const issues=document.querySelector("#studio-issues");const item=document.createElement("li");item.textContent="Could not load engineering report: "+error.message;issues.appendChild(item);});}else if(d.status==="failed"){clearInterval(pollHandle);button.disabled=false;button.innerHTML='Try another upload <span>→</span>';}}catch(err){clearInterval(pollHandle);setMessage(err.message);button.disabled=false;}};check();pollHandle=setInterval(check,2500);}
async function sendStemsToEngineering(){
 const id=window.STEM_CURRENT_COMPLETED_JOB;if(!id)return;
 const sendButton=document.querySelector("#send-to-engineering");if(sendButton){sendButton.disabled=true;sendButton.textContent="Preparing stem handoff…";}
 try{
  const response=await fetch(STEM_SEPARATION_API+"/api/jobs/"+id+"/results");const data=await response.json();if(!response.ok)throw new Error(data.error||"Could not retrieve separated stems.");
  const files=(data.files||[]).filter(file=>file.streamUrl&&file.stem);if(!files.length)throw new Error("No separated audio stems were found in this job.");
  if(!window.opener||window.opener.closed)throw new Error("Open the separation machine from the Engineering Room first. This page has no active Engineering Room tab to receive the stems.");
  window.opener.postMessage({type:"STEM_SEPARATION_RESULTS",jobId:id,apiBase:STEM_SEPARATION_API,files}, "https://demtaiwo1-eng.github.io");
  if(sendButton){sendButton.textContent="Stems sent to Engineering Room ✓";sendButton.disabled=true;}
  document.querySelector("#job-message").textContent=files.length+" separated stems have been sent to your Engineering Room timeline. Switch back to the Engineering Room tab to edit them.";
 }catch(error){if(sendButton){sendButton.disabled=false;sendButton.textContent="Send stems to Engineering Room →";}setMessage(error.message);}
}
document.querySelector("#send-to-engineering")?.addEventListener("click",sendStemsToEngineering);
function setProgress(n){document.querySelector("#progress-bar").style.width=Math.max(2,Math.min(100,n))+"%";}
function setMessage(s){document.querySelector("#job-message").textContent=s;}
