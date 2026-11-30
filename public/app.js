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
 const response=await fetch(window.STEM_API_BASE+"/api/jobs/"+id+"/results");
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
 button.disabled=true;button.textContent="Uploading audio…";jobPanel.hidden=true;transferPanel.hidden=false;if(isStudioZip){studioConsole.hidden=false;["inspect","separate","vocals","qc","mix"].forEach(s=>markStudio(s,"active","Queued"));document.querySelector("#studio-gate").textContent="SESSION QUEUED";}
 document.querySelector("#download-link").hidden=true;
 document.querySelector("#job-title").textContent="Preparing your stems";
 document.querySelector("#job-state").textContent="UPLOADING";
 setTransferProgress(0);
 // The browser keeps the selected attachment as a local File object; no second copy is made.
 localBar.style.width="100%";localPercent.textContent="Ready";transferStage.textContent="File ready on this device";
 (async()=>{
 try{
   const sourceType=file.name.toLowerCase().endsWith(".zip")?"zip":"audio";
   const init=await fetch(window.STEM_API_BASE+"/api/jobs/upload-url",{method:"POST",headers:{"Content-Type":"application/json","apikey":window.STEM_SUPABASE_KEY},body:JSON.stringify({name:file.name,sizeBytes:file.size,contentType:file.type||"application/octet-stream",sourceType,outputFormat:document.querySelector("#output-format")?.value||"wav"})});
   const session=await init.json();if(!init.ok)throw new Error(session.error||"Could not prepare secure upload.");
   const upload=new tus.Upload(file,{
     endpoint:window.STEM_SUPABASE_URL+"/storage/v1/upload/resumable",
     chunkSize:6*1024*1024,
     retryDelays:[0,1000,3000,5000,10000,20000],
     storeFingerprintForResuming:false,
     removeFingerprintOnSuccess:true,
     headers:{"apikey":window.STEM_SUPABASE_KEY,"x-signature":session.upload.token},
     metadata:{bucketName:session.upload.bucket,objectName:session.upload.path,contentType:file.type||"application/octet-stream"},
     onProgress:(sent,total)=>{const percent=Math.round(sent/total*100);setTransferProgress(percent);transferStage.textContent=percent>=100?"Upload received — verifying private storage…":"Resumable secure upload · "+percent+"%";},
     onError:error=>failUpload("Upload interrupted: "+error.message),
     onSuccess:async()=>{
       try{
         const done=await fetch(window.STEM_API_BASE+"/api/jobs",{method:"POST",headers:{"Content-Type":"application/json","apikey":window.STEM_SUPABASE_KEY},body:JSON.stringify({id:session.id,key:session.key,name:session.name,sizeBytes:session.sizeBytes,contentType:file.type||"application/octet-stream",sourceType:session.sourceType,outputFormat:session.outputFormat})});
         const result=await done.json();if(!done.ok)throw new Error(result.error||"Upload could not be queued.");
         transferStage.textContent="Saved privately. Starting audio separation…";
         setTimeout(()=>{transferPanel.hidden=true;jobPanel.hidden=false;setProgress(5);setMessage("Upload complete. The separation model is starting…");poll(result.id);},350);
       }catch(error){failUpload(error.message);}
     }
   });
   upload.start();
 }catch(error){failUpload(error.message);}
})();
});
function failUpload(message){transferStage.textContent=message;document.querySelector("#job-state").textContent="ERROR";button.disabled=false;button.textContent="Try again →";}
function setTransferProgress(n){const value=Math.max(0,Math.min(100,n));transferBar.style.width=value+"%";transferPercent.textContent=value+"%";}
function poll(id){if(pollHandle)clearInterval(pollHandle);const check=async()=>{try{const r=await fetch(window.STEM_API_BASE+"/api/jobs/"+id);const d=await r.json();if(!r.ok)throw new Error(d.error||"Could not read job status.");setProgress(d.progress||5);setMessage(d.message||d.status);updateStudioProgress(d.progress||5,d.status);document.querySelector("#job-state").textContent=d.status.toUpperCase();document.querySelector("#job-title").textContent=d.status==="completed"?"Your stem pack is ready":d.status==="failed"?"Processing needs attention":"Separating your audio";if(d.status==="completed"){clearInterval(pollHandle);const link=document.querySelector("#download-link");link.href=d.downloadUrl;link.hidden=false;button.disabled=false;button.innerHTML='Separate another song <span>→</span>';if(isStudioZip)renderStudioResults(id).catch(error=>{const issues=document.querySelector("#studio-issues");const item=document.createElement("li");item.textContent="Could not load engineering report: "+error.message;issues.appendChild(item);});}else if(d.status==="failed"){clearInterval(pollHandle);button.disabled=false;button.innerHTML='Try another upload <span>→</span>';}}catch(err){clearInterval(pollHandle);setMessage(err.message);button.disabled=false;}};check();pollHandle=setInterval(check,2500);}
function setProgress(n){document.querySelector("#progress-bar").style.width=Math.max(2,Math.min(100,n))+"%";}
function setMessage(s){document.querySelector("#job-message").textContent=s;}
