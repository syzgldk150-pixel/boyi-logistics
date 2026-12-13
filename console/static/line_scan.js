/* Keep the local photo, cropped scan and preview stream separate for each ticket. */
(() => {
  let trial;
  async function detectWithTrial(raw) {
    if (!window.ScanbotSDK) throw new Error("未加载 Scanbot 试用组件。");
    trial ||= ScanbotSDK.initialize({licenseKey:"",enginePath:"/static/vendor/scanbot/bin/document-scanner/"});
    const sdk=await trial;
    const image=ScanbotSDK.Config.Image.fromEncodedBinaryData(await raw.arrayBuffer());
    try {
      const d=await sdk.detectDocument(image);
      if(d?.status !== "OK") return null;
      return d.pointsNormalized.map(p=>[p.x,p.y]);
    } finally {image.release?.();}
  }
  const full=()=>[[0,0],[1,0],[1,1],[0,1]];
  function form(values) {
    const body=new FormData();
    for(const [key,value] of Object.entries(values)) {
      if (value instanceof Blob) body.append(key,value,key+".jpg");
      else body.set(key,value);
    }
    return body;
  }
  window.LineScan=({root,q,api,photo,today,open,err,guarded,load,row})=>{
    const dialog=q("#lw-scan"), find=s=>q(s,dialog), el=key=>find("[data-"+key+"]");
    const number=find("[name=own_no]"),date=find("[name=open_date]"), canvas=find("canvas");
    const context=canvas.getContext("2d"), file=find('[type="file"]');
    const tools=["corners","rotate","raw","region","read","save","retake"];
    const say=t=>{el("result").textContent=t;};
    let camera, raw, scan, bitmap, points, rotation, mode, activePoint, region, counter=0;
    let ticket=0, reading=0, objectURL="", recent=[], connected=false, editCounter=0, current=row;
    let receiving=false;
    function buttons() {
      el("shoot").disabled=!connected || !!raw || receiving;
      for (const key of tools) {
        el(key).disabled=!raw || (["save","read","region"].includes(key) && (!scan || mode==="corners"));
      }
      file.disabled=!!raw || receiving;
      el("corners").textContent=mode==="corners"?"应用裁切":"调整四角";
      el("region").textContent=mode==="region"?"取消框选":"框选单号";
    }
    function clear() {
      ++ticket; ++reading; ++editCounter;
      if(objectURL) URL.revokeObjectURL(objectURL);
      objectURL="";raw=null;scan=null;bitmap?.close();bitmap=null;mode="";points=null;
      rotation=0;region=null;activePoint=-1;receiving=false;file.value="";
      canvas.width=1;canvas.height=1;
      number.value=current?.own_no || "";number.readOnly=!!current;
      buttons();err(dialog);
    }
    function draw() {
      if (!bitmap) return;
      const factor=Math.min(1,1320/Math.max(bitmap.width,bitmap.height));
      canvas.width=Math.round(bitmap.width*factor);canvas.height=Math.round(bitmap.height*factor);
      const w=canvas.width,h=canvas.height;
      context.drawImage(bitmap,0,0,w,h);
      const css=getComputedStyle(root);
      context.strokeStyle=css.getPropertyValue("--brand-red");
      context.lineWidth=Math.max(3,w/260);
      context.fillStyle=css.getPropertyValue("--bg-surface");
      if (mode==="corners") {
        context.beginPath();
        points.forEach(([x,y])=>context.lineTo(w*x,h*y));
        context.closePath();context.stroke();
        points.forEach(([x,y],i)=>{
          context.beginPath();context.arc(w*x,h*y,i===activePoint?20:14,0,Math.PI*2);context.fill();context.stroke();
        });
      } else if (region) {
        const [x,y,a,b]=region;
        context.strokeRect(x*w,y*h,(a-x)*w,(b-y)*h);
      }
    }
    async function preview(blob,id) {
      const img=await createImageBitmap(blob);
      if (id!==ticket) {img.close();return false;}
      bitmap?.close();bitmap=img;draw();return true;
    }
    async function recognize() {
      const id=++reading, version=editCounter;
      if(!scan || !bitmap || mode==="corners") return;
      const [x,y,a,b]=region || [0.58,0,1,0.26];
      const crop=document.createElement("canvas");
      const width=(a-x)*bitmap.width,height=(b-y)*bitmap.height;
      crop.width=Math.min(width,1500);
      crop.height=Math.min(height,1400);
      crop.getContext("2d").drawImage(bitmap,x*bitmap.width,y*bitmap.height,width,height,0,0,crop.width,crop.height);
      say("正在识别预印流水号…");
      if (!current) number.value="";
      try {
        const part=await new Promise(resolve=>crop.toBlob(resolve,"image/jpeg",0.96));
        if (id!==reading) return;
        const result=await api("recognize",form({crop:part}));
        if(id!==reading || version!==editCounter) return;
        if (current && current.own_no!==result.own_no) {
          number.value="";
          say("识别号 "+result.own_no+" 与所选单号 "+current.own_no+" 不同，请核对原图并重新输入。");
          number.readOnly=false;
          return;
        }
        number.value=result.own_no;say("已识别，请核对单号，按 Tab 确认保存。");
      }catch(e){if(id!==reading || version!==editCounter) return;say(e.message);}
      number.focus();number.select();
    }
    async function correct() {
      const id=++ticket;
      ++reading;scan=null;mode="";region=null;buttons();err(dialog);say("正在裁正原图…");
      try {
        if (root.dataset.trial==="1" && !points) {
          const detected=await detectWithTrial(raw);
          if(id!==ticket) return;
          if(!detected) throw new Error("Scanbot 未找到纸张边界，请手动调整。");
          points=detected;
        }
        const data=await api("process",form({original:raw,points:JSON.stringify(points),rotation}));
        if (id!==ticket) return;
        if (!data.points || !data.scan) throw new Error("未找到纸张边界，请手动调整四角。");
        points=data.points;
        const blob=new Blob([Uint8Array.from(atob(data.scan),c=>c.charCodeAt(0))],{type:"image/jpeg"});
        if (!await preview(blob,id)) return;
        scan=blob;buttons();recognize();
      } catch(e) {
        if (id!==ticket) return;
        say(e.message);await adjust();
      }
    }
    async function adjust() {
      ++reading;scan=null;mode="corners";points ||= full();activePoint=0;buttons();
      if(!await preview(raw,++ticket)) return;
      say("拖动四角后应用裁切。也可聚焦图片，按 1 至 4 选角，用方向键移动。");
    }
    async function receive(blob) {
      if (!dialog.open || raw) return;
      receiving=false;raw=blob;buttons();
      try {
        if(blob.type!=="image/jpeg" || blob.size>15*1024*1024) throw new Error("请选择 15 MB 以内的 JPEG 原图。");
        const id=ticket;
        const probe=await createImageBitmap(blob);
        const valid=Math.max(probe.width,probe.height)>=1280 && probe.width*probe.height<=25000000;
        probe.close();
        if(id!==ticket) return;
        if(!valid) throw new Error("照片长边至少需要 1280 像素，总像素不超过 2500 万。");
        objectURL=URL.createObjectURL(blob);await correct();
      } catch(e) {clear();err(dialog,e.message);}
    }
    function pair() {
      camera?.close();connected=false;receiving=false;buttons();
      el("qr").hidden=el("approve").hidden=true;
      el("camera").textContent="手机扫码连接，二维码两分钟内有效。";
      camera=window.LineCamera({video:find("video"),qr:el("qr"),approve:el("approve"),
        say:text=>{el("camera").textContent=text;},
        ready:state=>{connected=state;receiving=false;buttons();if (state && !raw) el("shoot").focus();},receive:blob=>{connected=true;receive(blob);}});
    }
    function position(e) {
      const rect=canvas.getBoundingClientRect();
      return [Math.min(1,Math.max(0,(e.clientX-rect.left)/rect.width)),Math.min(1,Math.max(0,(e.clientY-rect.top)/rect.height))];
    }
    canvas.onpointerdown=e=>{
      if(!mode) return;
      canvas.setPointerCapture(e.pointerId);
      const [x,y]=position(e);
      if(mode==="corners"){
        const d=points.map(([a,b])=>Math.hypot(a-x,b-y));
        activePoint=d.indexOf(Math.min(...d));points[activePoint]=[x,y];
      }else region=[x,y,x,y];
      draw();
    };
    canvas.onpointermove=e=>{
      if(!canvas.hasPointerCapture(e.pointerId)) return;
      if(mode==="corners") points[activePoint]=position(e);
      else if(region) region.splice(2,2,...position(e));
      draw();
    };
    canvas.onpointerup=e=>{
      if (canvas.hasPointerCapture(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
      if(mode==="region" && region) {
        const [x,y,a,b]=region;
        if(Math.abs(x-a)<0.02 || Math.abs(y-b)<0.02) {region=null;draw();say("请拖动框选单号。");return;}
        region=[Math.min(x,a),Math.min(y,b),Math.max(x,a),Math.max(y,b)];
        mode="";buttons();draw();recognize();
      }
    };
    canvas.onkeydown=e=>{
      if(mode!=="corners") return;
      if (/^[1-4]$/.test(e.key)) activePoint=Number(e.key)-1;
      const move={ArrowLeft:[0,-1],ArrowRight:[0,1],ArrowUp:[1,-1],ArrowDown:[1,1]}[e.key];
      if(move && activePoint>=0) {
        e.preventDefault();
        const [axis,step]=move;
        points[activePoint][axis]=Math.min(1,Math.max(0,points[activePoint][axis]+step*0.005));
      }
      draw();
    };
    el("pair").onclick=pair;
    el("corners").onclick=()=>mode==="corners"?correct():adjust();
    el("rotate").onclick=()=>{rotation=(rotation+90)%360;correct();};
    el("raw").onclick=()=>photo(objectURL,"原始照片");
    el("region").onclick=()=>{
      ++reading;region=null;mode=mode==="region"?"":"region";buttons();draw();
      say(mode?"拖动框选流水号，松开后重新识别。":"请检查单号。");
    };
    el("read").onclick=recognize;
    el("retake").onclick=()=>{clear();say("请重新拍摄。");el("shoot").focus();};
    el("shoot").onclick=()=>{if(connected&&!raw&&camera.shoot()){receiving=true;buttons();}};
    file.onchange=()=>{if(file.files.length) receive(file.files[0]);};
    number.oninput=()=>{editCounter++;say("请核对单号。");};
    el("save").onclick=()=>guarded(dialog,el("save"),async()=>{
      const own=number.value.trim(), billing=date.value;
      if (!scan || !/^[0-9]{1,62}$/.test(own) || !billing) throw new Error("请填写预印数字号和开单日期。");
      if (current && current.own_no!==own) throw new Error("单号与所选运单不符，请核对。");
      ++reading;
      const panel=q(".lw-capture",dialog);
      panel.inert=true;
      try {
        if(!current) {
          const matches=await api("list?q="+encodeURIComponent(own));
          const existing=matches.rows.find(r=>r.own_no===own);
          if(existing) {
            if(existing.archive!=="未存档") throw new Error("该票已有原图，请关闭扫描并在运单列表查看。");
            if(!await window.boyiAsk("已有 "+existing.open_date+" 的运单 "+own+"，是否为该票补扫原单？")) return;
            current=existing;date.value=existing.open_date;
          }
        }
        const result=await api("archive",form({own_no:own,open_date:current?.open_date||billing,
          id:current?.id||"",revision:current?.revision||"",original:raw,scan}));
        if(result.archived) counter++;
        el("counter").textContent="已存档 "+counter+" 票";
        recent=[own+(result.archived?" ✓":" 待存档"),...recent].slice(0,4);
        el("recent").textContent=recent.join("　");
        current=null;clear();date.value=billing;date.disabled=false;
        say(result.archived?"已存档，请放置下一张单据。":"NAS 暂不可用，已保留两份图片，请在列表重试存档。");
        load(1);
      } finally {panel.inert=false;}
    }).finally(()=>{buttons();if(!raw) el("shoot").focus();});
    dialog.onkeydown=e=>{
      if (e.repeat || e.isComposing || dialog.dataset.saving) return;
      if(e.key==="Tab" && !e.shiftKey && e.target===number && !el("save").disabled && number.value.trim()){
        e.preventDefault();el("save").click();
      } else if (e.code==="Space" && !e.target.closest("input,textarea,button,select,[contenteditable]") && !el("shoot").disabled) {
        e.preventDefault();el("shoot").click();
      }
    };
    const close=()=>{camera?.close();clear();window.removeEventListener("pagehide",close);};
    window.addEventListener("pagehide",close);
    dialog.onclose=close;
    open(dialog,"连续扫描");date.value=row?.open_date || today();date.disabled=!!row;
    el("counter").textContent="已存档 0 票";el("recent").textContent="";
    clear();say("拍摄后自动裁正，人工核对后保存。");pair();
  };
})();
