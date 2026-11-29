import json, os, re, shutil, subprocess, sys, tempfile, zipfile
from pathlib import Path, PurePosixPath
from datetime import datetime, timezone

BASE=Path(__file__).resolve().parent
OUT=BASE/"output"
AUDIO={".wav",".mp3",".flac",".m4a",".aac",".ogg",".opus",".aiff",".aif"}
MODEL="htdemucs"

def ffmpeg():
    import imageio_ffmpeg
    exe=imageio_ffmpeg.get_ffmpeg_exe()
    os.environ["PATH"]=str(Path(exe).parent)+os.pathsep+os.environ.get("PATH","")
    return exe

def extract(zf,dest):
    if zf.stat().st_size>300*1024*1024: raise ValueError("ZIP exceeds 300 MB.")
    found=[]; total=0; root=dest.resolve()
    with zipfile.ZipFile(zf) as arc:
        for n,info in enumerate(arc.infolist()):
            if info.is_dir(): continue
            if n>=250: raise ValueError("ZIP exceeds 250 files.")
            rel=PurePosixPath(info.filename.replace("\\","/"))
            if rel.is_absolute() or ".." in rel.parts or (rel.parts and ":" in rel.parts[0]):
                raise ValueError("Unsafe ZIP path rejected.")
            mode=(info.external_attr>>16)&0xFFFF
            if mode and (mode&0o170000) not in (0,0o100000): raise ValueError("Special ZIP entry rejected.")
            total+=info.file_size
            if total>1200*1024*1024: raise ValueError("Expanded ZIP exceeds 1.2 GB.")
            target=(root/Path(*rel.parts)).resolve()
            if root not in target.parents: raise ValueError("ZIP path escapes extraction folder.")
            target.parent.mkdir(parents=True,exist_ok=True)
            with arc.open(info) as src,target.open("wb") as dst: shutil.copyfileobj(src,dst,1024*1024)
            if target.suffix.lower() in AUDIO and target.stat().st_size: found.append(target)
    if not found: raise ValueError("No supported audio files found.")
    return sorted(found)

def choose(files):
    for i,p in enumerate(files,1): print(f"{i}. {p.name} ({p.stat().st_size/1048576:.1f} MB)")
    if len(files)==1: return files[0]
    while True:
        v=input("Select the FINISHED STEREO MIX number (Q to quit): ").strip().lower()
        if v=="q": raise KeyboardInterrupt
        if v.isdigit() and 1<=int(v)<=len(files): return files[int(v)-1]

def inspect(path,exe):
    probe=str(Path(exe).with_name("ffprobe"+Path(exe).suffix)); duration=None
    if Path(probe).exists():
        r=subprocess.run([probe,"-v","error","-show_entries","format=duration","-of","csv=p=0",str(path)],capture_output=True,text=True)
        try: duration=float(r.stdout.strip())
        except Exception: pass
    r=subprocess.run([exe,"-hide_banner","-i",str(path),"-af","volumedetect","-f","null","-"],capture_output=True,text=True)
    peak=re.search(r"max_volume:\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB",r.stderr or "")
    mean=re.search(r"mean_volume:\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB",r.stderr or "")
    return {"file":path.name,"duration_seconds":duration,"max_sample_level_dbfs":peak.group(1) if peak else None,
            "mean_level_dbfs":mean.group(1) if mean else None,"analysis_ok":r.returncode==0}

def main():
    print("\nSTEM LOCAL AI SEPARATION | Windows 10 | 8 GB RAM CPU profile")
    print("Four stems: vocals, drums, bass, other. No audio upload or paid service.")
    zf=Path(input("Full path to your ZIP: ").strip().strip('"'))
    if not zf.is_file() or zf.suffix.lower()!=".zip": raise ValueError("ZIP not found.")
    OUT.mkdir(exist_ok=True); work=Path(tempfile.mkdtemp(prefix="stem-work-"))
    job=OUT/(re.sub(r"[^A-Za-z0-9._-]+","-",zf.stem)[:45]+"-"+datetime.now().strftime("%Y%m%d-%H%M%S"))
    try:
        incoming=work/"in"; incoming.mkdir()
        print("Checking and extracting ZIP safely...")
        mix=choose(extract(zf,incoming)); job.mkdir()
        shutil.copy2(zf,job/"original-production.zip")
        selected=job/("source-mix"+mix.suffix.lower()); shutil.copy2(mix,selected)
        exe=ffmpeg()
        cmd=[sys.executable,"-m","demucs","-n",MODEL,"-d","cpu","--shifts","1","--overlap","0.25","--segment","7","--float32","-o",str(job/"separated"),str(selected)]
        print("Separating on CPU. This may take a long time; close other apps and keep PC plugged in.")
        if subprocess.run(cmd,cwd=BASE).returncode: raise RuntimeError("Demucs failed; close other applications and retry.")
        source=job/"separated"/MODEL/selected.stem; stems=job/"stems"; stems.mkdir()
        names=["vocals.wav","drums.wav","bass.wav","other.wav"]; good=[]
        for name in names:
            p=source/name
            if p.is_file() and p.stat().st_size>44:
                dest=stems/name; shutil.copy2(p,dest); good.append(dest)
        missing=sorted(set(names)-{p.name for p in good})
        report={"job":job.name,"created_utc":datetime.now(timezone.utc).isoformat(),"model":MODEL,"device":"cpu",
          "source":selected.name,"stems":[p.name for p in good],"missing":missing,
          "qc":[inspect(p,exe) for p in good],
          "status":"REWORK_REQUIRED" if missing else "LISTENING_REVIEW_REQUIRED",
          "note":"Automated file and level checks do not prove audio quality. Human listening is mandatory. No EBU R128 or oversampled true-peak certification."}
        (job/"QC-REPORT.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
        (job/"QC-REPORT.txt").write_text("STEM QC REPORT\nStatus: "+report["status"]+"\n"+json.dumps(report["qc"],indent=2)+"\n\nListen for bleed, artefacts, phase, alignment, clipping and missing content before mixdown.\n",encoding="utf-8")
        archive=OUT/(job.name+"-RESULTS.zip"); shutil.make_archive(str(archive.with_suffix("")),"zip",root_dir=job)
        print("\n",report["status"],"\nOutput:",job,"\nResults ZIP:",archive)
    finally: shutil.rmtree(work,ignore_errors=True)

if __name__=="__main__":
    try: main()
    except KeyboardInterrupt: print("Cancelled.")
    except Exception as e: print("WORKER ERROR:",e); input("Press Enter to close...")
