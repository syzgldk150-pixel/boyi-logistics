(() => {
  "use strict";
  const root = document.getElementById("voice-root");
  if (!root || root.dataset.bound) return;
  root.dataset.bound = "yes";
  const $ = id => document.getElementById("voice-" + id);
  const body = $("body"), roles = JSON.parse(root.dataset.roles);
  const labels = {READY:"待确认", BLOCKED:"已排除", APPROVED:"等待拨号", CALLING:"正在拨打", DRAFT:"待确认", PAUSED:"已暂停",
    RUNNING:"执行中", DIALING:"拨号中", ACTIVE:"通话中", MANUAL:"人工接手", RINGING:"来电振铃", MISSED:"未接",
    REFUSED:"已拒绝", CALLBACK:"待回电", COMPLETED:"通话结束", PENDING:"等待回执", SENT:"已发送", DELIVERED:"已送达",
    FAILED:"失败", UNKNOWN:"结果待核实", NOTIFIED:"已通知", TODO:"待跟进", WAITING:"等待接管", CLAIMED:"已认领", TAKEN:"已接手",
    DONE:"已处理", INTERRUPTED:"通话中断，录音待核实", PARTIAL:"录音中断", SAVED:"录音已保存", ERROR:"录音保存失败", NONE:"无录音"};
  let data, view = "", query = "", loadedVersion = "", busy = false, refreshId = 0, dirty = false;
  const urls = new Set();
  const el = (tag, cls, text) => {
    const item = document.createElement(tag);
    if (cls) item.className = cls;
    if (text !== undefined) item.textContent = text;
    return item;
  };
  const row = (...children) => { const r=el("div","voice-row");r.append(...children);return r; };
  const actions = (...children) => {const a=el("div","voice-actions");a.append(...children);return a;};
  const p = text => el("p","",text);
  const strong = text => el("strong","",text);
  const badge = (text,style="") => el("span","v-label "+style,labels[text]||text);
  const stamp = value => value ? new Date(value+"Z").toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}) : "";
  const link = (text,target) => {const a=el("a","",text);a.href="#"+target;return a;};
  const box = (title, note) => {const n=el("section","v-panel");n.append(el("h2","",title));if(note)n.append(p(note));body.append(n);return n;};
  function warn(message="") {$("error").hidden=!message;$("error").textContent=message;}
  async function api(name, payload={}, signal) {
    const id=crypto.randomUUID();
    const res=await fetch("/ai-service/"+name,{method:"POST",signal,headers:{"Content-Type":"application/json","X-Browser-Request-UUID":id},
      body:JSON.stringify({...payload,request_id:id.replaceAll("-","")}),cache:"no-store"});
    const out=await res.json().catch(()=>({}));
    if(!res.ok || !out.ok) throw new Error(out.message||"无法读取客服数据，请检查登录和服务状态。");
    if(name==="status"&&(!out.data?.device||!out.data.config||!out.data.counts||!out.data.knowledge||
      !["batches","calls","versions","blocked"].every(key=>Array.isArray(out.data[key])))){
      throw new Error("客服数据不完整，已停止显示旧记录。请刷新或检查服务连接。");
    }
    return out.data;
  }
  async function use(fn){
    if(busy)return;
    busy=true;
    warn();
    try{await fn();}catch(e){warn(e.message);}finally{busy=false;}
  }
  function button(title,fn,primary=false){
    const b=el("button",primary?"primary-btn":"ghost-btn",title);
    b.type="button";
    b.onclick=()=>use(async()=>{b.disabled=true;try{await fn();}finally{b.disabled=false;}});
    return b;
  }
  function field(name,value="",type="text",disabled=false){
    const label=el("label","v-fill",name);
    const input=el(type==="textarea"?"textarea":"input");
    if(type==="checkbox"){input.type=type;input.checked=!!value;label.prepend(input);}
    else {if(type!=="textarea")input.type=type;input.value=value??"";label.append(input);}
    input.disabled=disabled;
    return {label,input};
  }
  const confirmAction = message => window.BoyiFeedback.confirm(message,{ok:"确认",cancel:"取消"});
  async function perform(op,payload={},confirmText=""){
    if(confirmText && !await confirmAction(confirmText))return;
    const result=await api(op,payload);
    dirty=false;
    await refresh();
    return result;
  }
  const labLabels={offline:"未连接",syncing:"正在同步",paused:"已暂停",ready:"已就绪",busy:"使用中"};
  let labControls,signalPending=false;
  function labStatus(lab){
    const state=Object.hasOwn(labLabels,lab?.state)?lab.state:"unknown";
    const sameVersion=/^[a-f0-9]{32}$/.test(data?.published||"")&&lab?.version===data.published;
    const ready=state==="ready"&&sameVersion;
    const enabled=ready&&lab.preview===true;
    const testing=state==="busy"&&lab.preview===true&&sameVersion;
    const title=state==="ready"&&!sameVersion?"版本未确认":labLabels[state]||"状态未知";
    const reasons={
      offline:"试用线路未连接。请在笔记本启动 MaxKB 试用包。",
      paused:"试用线路的 AI 电话已暂停。请在笔记本检查 MaxKB 和可用内存。",
      syncing:"正在核对已发布的知识，请稍候。",
      busy:"工作站正在使用，请结束当前任务后再试。",
      unknown:"无法确认本地检索状态，请刷新或检查后台连接。"
    };
    let note=state!=="unknown"&&typeof lab.reason==="string"&&lab.reason.trim()||reasons[state];
    if(testing)note="正在试问已发布知识，请稍候。";
    if(state==="ready"){
      if(!data?.published)note="暂无已发布知识，请先在知识库审核发布。";
      else if(!sameVersion)note="工作站与当前发布版本不一致，请刷新并检查同步状态。";
      else note=enabled?"本地试用线路仅开放知识试问，未启用电话接听。":"请在笔记本切换至试问模式后再试。";
    }
    const chip=$("lab-state");
    if(chip.textContent!==title)chip.textContent=title;
    chip.className="v-label "+(ready?"v-good":["busy","syncing"].includes(state)?"":"v-warn");
    if($("lab-note").textContent!==note)$("lab-note").textContent=note;
    labControls?.update(enabled,note,testing);
  }
  function publishedTrial(){
    const published=data.published;
    const reviewed=data.versions.find(item=>item.id===published)?.reviewed;
    const version=reviewed?"发布于 "+stamp(reviewed):"当前发布版本";
    const panel=box("MaxKB 已发布知识试问",published?version+"。试问不使用草稿，不查单、不接听电话、不发短信。":"尚无已发布知识，请先保存草稿并审核发布。");
    panel.classList.add("v-lab-panel");
    const question=field("通用业务问题"),input=question.input;
    input.maxLength=200;input.autocomplete="off";
    input.placeholder="例如，家人可以代领吗？";
    input.setAttribute("aria-describedby","voice-lab-help voice-lab-result");
    const submit=el("button","ghost-btn","MaxKB 试问");
    submit.type="submit";
    const form=el("form","voice-actions v-lab-form");
    const help=p("");
    const result=el("div","v-lab-result");
    help.id="voice-lab-help";result.id="voice-lab-result";result.setAttribute("role","status");
    form.append(question.label,submit);
    panel.append(form,help,result);
    let enabled=false,valid=false,request;
    function clear(){
      input.removeAttribute("aria-invalid");
      result.classList.remove("v-failed");
      result.replaceChildren();
    }
    function reveal(){
      if(form.contains(document.activeElement)||document.activeElement===document.body){
        result.scrollIntoView({block:"nearest",behavior:"instant"});
      }
    }
    function fail(message){
      result.classList.add("v-failed");
      result.textContent=message;
      reveal();
    }
    function controls(){
      submit.disabled=!enabled||!!request;
      input.disabled=!enabled&&!(request&&valid);
      input.readOnly=!!request;
    }
    labControls={
      update(allowed,note,testing){
        // The same preview connection reports busy while its response is pending.
        if(valid&&!allowed&&!testing){
          request?.abort();
          clear();
        }
        valid=allowed||testing;
        enabled=allowed;
        controls();
        const hint=enabled?"只输入中文问题，请勿填写姓名、号码、运单或详细地址。":note;
        if(help.textContent!==hint)help.textContent=hint;
      }
    };
    labStatus(data.device.lab);
    input.oninput=clear;
    input.onkeydown=e=>{if(e.key==="Enter"&&(e.isComposing||e.repeat))e.preventDefault();};
    form.onsubmit=async e=>{
      e.preventDefault();
      if(!enabled||request||busy||view!=="book")return;
      clear();
      const text=input.value.trim();
      if(!/^[\p{Script=Han}，。！？、；：“”‘’（）…\s?!,.]{1,200}$/u.test(text)||!/\p{Script=Han}/u.test(text)||
        /姓名|我叫|我姓|身份证号|住址|收件人是|联系人|手机号是|小区|单元|栋|门牌|号楼|号房|住在|[零一二两三四五六七八九〇幺]{4}/.test(text)){
        fail("请改为通用中文问题，去掉姓名、号码、单号和详细地址。");
        input.setAttribute("aria-invalid","true");input.focus();return;
      }
      const pageId=refreshId;
      request=new AbortController();
      const timerId=setTimeout(()=>request.abort(),15000);
      window.BoyiFeedback.buttonBusy(submit,true,"检索中…");
      controls();
      try{
        const r=await api("labtry",{text,published},request.signal);
        if(!form.isConnected||pageId!==refreshId||!valid||request.signal.aborted)return;
        if(r?.published!==published||typeof r.reply!=="string"||!r.reply.trim()||
          !["answer","handoff"].includes(r.action)||![r.hits,r.elapsed_ms].every(v=>Number.isSafeInteger(v)&&v>=0)){
          throw new Error("试问结果不完整或发布版本已变更，请刷新后重试。");
        }
        const summary=p("");
        summary.append(strong(r.action==="answer"?"已发布答复":"建议转人工"),"　命中 "+r.hits+" 条 · 耗时 "+r.elapsed_ms+" 毫秒");
        result.append(summary,p(r.reply));
        reveal();
      }catch(error){
        if(form.isConnected&&pageId===refreshId&&valid){
          fail(request.signal.aborted?"试问超时，请检查工作站后重试。":error instanceof TypeError?"试问失败，请检查网络连接。":error.message);
        }
      }finally{
        clearTimeout(timerId);request=null;
        window.BoyiFeedback.buttonBusy(submit,false);controls();
      }
    };
  }
  function line(d){
    data.device.lab=d.lab;
    labStatus(d.lab);
    $("device").textContent=!d.connected?"设备离线":!d.bluetooth?"手机已连接，蓝牙未就绪":d.busy?"正在通话":"线路空闲";
    $("wait").hidden=!d.waiting;
    const station=body.querySelector("[data-workstation]");
    if(station)station.textContent=d.trial_online?(d.trial_busy?"测试通话中":"已连接"):"未连接";
  }
  function showHome(){
    const stats=el("section","v-panel v-counts");
    for(const [title,key,target] of [["今日外呼","outgoing","sessions"],["今日接听","incoming","incoming"],["今日未接","missed","tasks"],["短信已发","sms","sessions"],["待处理","todo","tasks"]]){
      const a=link(title,target);a.append(el("b","",data.counts[key]));stats.append(a);
    }
    body.append(stats);
    const b=box("自提到货通知","核实名单后由员工确认拨打。未接客户由人工决定是否重拨或发短信。");
    if(!data.batches.length)b.append(p("暂无待确认或进行中的批次。"));
    for(const batch of data.batches)b.append(row(strong(stamp(batch.created)),badge(batch.state),p(batch.items.length+" 组"),link("查看名单","batches")));
    if(!data.published)b.append(row(p("首次使用请发布网点资料和话术，再配置设备与业务账号。"),link("维护知识库","book")));
    calls(data.calls.filter(c=>c.todo&&c.todo!=="DONE").slice(0,6),"待跟进电话",true);
  }
  function showBatches(){
    if(!data.batches.length)box("暂无待确认名单","在允许的时间内生成名单。已完成的联系记录可在客户会话中查看。");
    for(const batch of data.batches){
      const b=box("到货通知 · "+stamp(batch.created),batch.reason||"每个号码单独核实，同一收件人的多票新货合并通知。");
      const checks=[];
      b.append(badge(batch.state));
      if(batch.state==="DRAFT"&&roles.operate){
        const all=field("全选可通知客户",false,"checkbox");
        all.input.onchange=()=>checks.forEach(x=>{x.checked=all.input.checked;});
        b.append(actions(all.label,button("确认批量拨号",async()=>{
          const ids=checks.filter(c=>c.checked).map(c=>c.value);
          if(!ids.length)throw new Error("请先勾选通知对象");
          await perform("confirm",{id:batch.id,ids},"向勾选的 "+ids.length+" 组客户依次拨打真实电话？完成到货通知后将发送地址短信。");
        },true)));
      } else if(roles.operate){
        const op=batch.state==="RUNNING"?"pause":"resume";
        b.append(actions(button(op==="pause"?"暂停":"继续拨号",()=>perform(op,{id:batch.id},op==="resume"?"确认继续拨打剩余客户？":"")),
          button("停止本批",()=>perform("stop",{id:batch.id},"停止后不再拨打剩余客户，当前通话继续。"))));
      }
      if(!batch.items.length)b.append(p("本次查询无数据。"));
      for(const item of batch.items){
        const r=row();
        if(item.state==="READY"&&roles.operate){
          const choice=field(item.phone,false,"checkbox");choice.input.value=item.id;checks.push(choice.input);r.append(choice.label);
        }else r.append(strong(item.phone));
        r.append(el("span","v-fill",item.bills.join("、")),badge(item.state),p(item.reason));b.append(r);
      }
    }
  }
  function openBill(code){query=code;if(view==="sessions")return refresh();location.hash="sessions";}
  function calls(list,title,tasks=false){
    const b=box(title);
    if(!list.length)b.append(el("p","v-empty","暂无记录"));
    for(const c of list){
      const detail=el("details"), info=el("summary");
      info.append(stamp(c.started)+"　"+(c.direction==="TRIAL"?"测试来电":c.direction==="OUT"?"去电":"来电")+"　"+c.phone+"　",badge(c.state),"　"+(c.links.join("、")||"未关联单号"));
      if(c.todo)info.append("　",badge(c.todo,"v-warn"));
      detail.append(info);
      const a=actions();
      for(const code of c.links)a.append(button(code,()=>openBill(code)));
      if(roles.operate)a.append(button("关联单号",async()=>{
        const code=await BoyiFeedback.prompt("请核实来电和运单的关联。",{required:true,label:"完整单号"});
        if(code)await perform("link",{id:c.id,bill:code},"确认将通话及录音关联到 "+code+" ？");
      }));
      if(a.childElementCount)detail.append(a);
      detail.append(p((c.seconds!=null?"通话 "+c.seconds+" 秒 · ":"")+(c.media_state==="REFUSED"?"客户拒绝录音":labels[c.media_state]||"")));
      if(c.handover)detail.append(p(stamp(c.handover)+" 人工接管，AI 录音在此中断。"));
      for(const m of c.media){
        const media=actions(badge(m.kind==="AI"?"AI 通话":"人工补传"),p(m.hold?"纠纷保留":"保存至 "+stamp(m.expires)));
        if(roles.play)media.append(button("播放录音",async()=>{
          const audio=el("audio");audio.controls=true;
          const res=await api("play",{id:m.id});
          const raw=Uint8Array.from(atob(res.audio),ch=>ch.charCodeAt(0));
          const url=URL.createObjectURL(new Blob([raw],{type:res.mime}));urls.add(url);audio.src=url;
          media.replaceChildren(audio);await audio.play();
        }));
        if(roles.upload)media.append(button(m.hold?"取消保留":"纠纷保留",()=>perform("hold",{id:m.id,hold:!m.hold},"确认变更录音保留状态？")));
        detail.append(media);
      }
      if(roles.upload&&c.handover&&c.ended&&c.media_state!=="REFUSED"){
        const file=field("补传系统录音","","file");file.input.accept=".wav,.mp3,.m4a";
        detail.append(actions(file.label,button("上传录音",async()=>{
          const f=file.input.files[0];if(!f||f.size>20*1024*1024)throw new Error("请选择不超过 20 MB 的录音");
          const audio=await new Promise((ok,fail)=>{const reader=new FileReader();reader.onload=()=>ok(reader.result.split(",")[1]);reader.onerror=fail;reader.readAsDataURL(f);});
          await perform("upload",{id:c.id,audio},"确认录音属于当前通话？");
        })));
      }
      for(const turn of c.transcript)detail.append(p(stamp(turn.at)+"　"+turn.speaker+"　"+turn.text));
      if(c.sms_state)detail.append(row(badge("地址短信"),badge(c.sms_state),p(stamp(c.sms_time)+" "+c.content)));
      if(c.reason)detail.append(p(c.reason+(c.alert_state?" · 飞书提醒"+labels[c.alert_state]:"")));
      if(c.result_text)detail.append(p("处理结果　"+c.result_text));
      const tools=actions();
      if(roles.operate){
        if(c.state==="MISSED"&&c.direction==="OUT"&&c.todo!=="DONE"){
          tools.append(button("人工重拨",()=>perform("redial",{id:c.id},"确认重新拨打 "+c.phone+" ？")));
          if(!c.sms_state)tools.append(button("发地址短信",()=>perform("sms",{id:c.id},"确认向 "+c.phone+" 发送地址短信？")));
        }
        if(c.todo&&!["DONE","WAITING"].includes(c.todo)){
          if(!c.owner_id)tools.append(button("认领",()=>perform("claim",{id:c.id})));
          if(c.todo==="CLAIMED"&&c.phone!=="未知号码")tools.append(button("查看回电号码",async()=>{
            const {phone}=await api("callback",{id:c.id});
            await window.BoyiFeedback.confirm("回电号码 "+phone+"，仅用于本次物流服务。本次查看已记录。",{ok:"知道了",cancel:"关闭"});
          }));
          tools.append(button("完成处理",async()=>{
            const result=await BoyiFeedback.prompt("请记录处理结果。",{required:true,label:"处理结果",multiline:true});
            if(result)await perform("finish",{id:c.id,result});
          },true));
        }
        if(c.direction!=="TRIAL"&&c.phone!=="未知号码")tools.append(button("停止联系",()=>perform("block",{id:c.id},"屏蔽该号码的后续外呼与短信？")));
      }
      if(tools.childElementCount)detail.append(tools);
      if(tasks&&list.length<4)detail.open=true;
      b.append(detail);
    }
  }
  function sessions(){
    const b=box("按单号查看会话","查询单票可查看全部通话和短信。合并通知的录音由多票共享。");
    const x=field("完整运单号",query,"search");
    const search=()=>{query=x.input.value.trim();return refresh();};
    x.input.onkeydown=e=>{if(e.key==="Enter")use(search);};
    b.append(actions(x.label,button("查询会话",search,true),button("最近记录",()=>{query="";return refresh();})));
    calls(data.calls,query?"单号 "+query:"最近联系");
  }
  function book(content=data.knowledge,version=data.published){
    body.replaceChildren();loadedVersion=version;
    publishedTrial();
    const b=box("对客知识与话术",version===data.published&&version?"当前为已发布版本。编辑后请保存新草稿，审核通过才会用于通话。":"当前内容尚未发布。可试问，不会拨号或发送短信。");
    const selector=el("select");selector.setAttribute("aria-label","查看历史知识版本");
    selector.add(new Option("选择历史版本",""));
    for(const item of data.versions){
      selector.add(new Option(stamp(item.created)+" · "+(item.id===data.published?"使用中":item.reviewed?"已审核":"草稿")+" · "+item.author,item.id));
    }
    selector.value=version||"";
    selector.onchange=()=>use(async()=>{
      if(dirty&&!await confirmAction("切换版本会放弃未保存的编辑，继续？"))return;
      const id=selector.value;
      if(id){const content=await api("version",{id});dirty=false;book(content,id);}
    });
    b.append(actions(selector));
    const inputs={},grid=el("div","v-grid");
    for(const [key,title] of Object.entries({address:"提货地址",phone:"网点电话",hours:"营业时间",greeting:"来电问候",arrival:"到货通知",waiting:"等待人工",closing:"结束语",template:"短信模板"})){
      const f=field(title,content[key],["greeting","arrival","template"].includes(key)?"textarea":"text",!roles.operate);
      inputs[key]=f.input;grid.append(f.label);
    }
    b.append(grid,p("开场时系统统一说明 AI 身份和录音。短信中保留【博益物流】、{提货地址}、{营业时间}、{网点电话}。"));
    const kb=box("常见问答与处理规则","AI 从已发布的答案里选择回复。涉及报价、投诉、赔偿、承诺和不确定情况会主动转人工。");
    const entries=[];
    function add(entry){
      const type=el("select");type.setAttribute("aria-label","知识分类");
      for(const name of ["问答","规则","禁止"])type.add(new Option(name,name));
      type.value=entry.kind;type.disabled=!roles.operate;
      const q=field("问题或触发条件",entry.question,"text",!roles.operate);
      const a=field("对客答复或处理要求",entry.answer,"textarea",!roles.operate);
      const container=row(type,q.label,a.label);
      if(roles.operate)container.append(button("移除",()=>{dirty=true;container.remove();}));
      kb.append(container);
      entries.push({type,q,a,container});
    }
    for(const e of content.entries)add(e);
    if(roles.operate){
      const note=field("业务说明","","textarea");
      kb.append(actions(button("新增条目",()=>{dirty=true;add({kind:"问答",question:"",answer:""});}),note.label,button("AI 整理成条目",async()=>{
        add(await api("organize",{text:note.input.value}));dirty=true;
      })));
    }
    const current=()=>({...Object.fromEntries(Object.entries(inputs).map(([key,input])=>[key,input.value])),
      entries:entries.filter(x=>x.container.isConnected).map(x=>({kind:x.type.value,question:x.q.input.value,answer:x.a.input.value}))});
    const test=box("当前编辑内容试问与审核","使用本页正在编辑的内容，不调用本地 MaxKB。");
    const question=field("模拟客户提问"),answer=p("");
    const controls=actions(question.label,button("试问",async()=>{
      const r=await api("try",{knowledge:current(),text:question.input.value});
      answer.textContent=(r.action==="handoff"?"转人工 · ":"")+r.reply;
    }));
    if(roles.operate)controls.append(button("保存新草稿",async()=>{
      const id=(await api("draft",{knowledge:current()})).id;
      dirty=false;await refresh();book(await api("version",{id}),id);
    },true));
    if(roles.publish&&loadedVersion&&loadedVersion!==data.published)controls.append(button("审核并发布此版本",async()=>{
      if(dirty)throw new Error("请先保存改动为新草稿");
      await perform("publish",{id:loadedVersion,revision:data.revision},"确认已核实网点资料、话术和业务规则，发布此版本供客户使用？");
    }));
    test.append(controls,answer);
    for(const panel of [grid,kb])panel.oninput=()=>{dirty=true;};
  }
  async function workstation(){
    const panel=box("本地语音工作站","测试来电单独归档，不计入正式统计。请在电脑上手动开启接听，测试线路不能外呼或发送短信。");
    const state=p("正在检查授权…"), code=p("");
    code.setAttribute("role","status");
    panel.append(state);
    try{
      const d=await api("devices");
      if(!panel.isConnected)return;
      if(typeof d.online!=="boolean"||!("paired" in d))throw new Error("未收到工作站状态，请刷新重试。");
      state.textContent=d.paired?"已授权于 "+stamp(d.paired):"尚未绑定电脑";
      const status=badge(d.online?(d.busy?"测试通话中":"已连接"):"未连接");
      status.dataset.workstation="yes";
      const buttons=actions(status);
      if(!d.paired)buttons.append(button("生成配对码",async()=>{
        if(!await confirmAction("配对码仅供本人在工作站输入。生成后旧配对码立即失效，继续？"))return;
        code.textContent="";
        const result=await api("pair");
        if(!panel.isConnected)return;
        if(!/^[A-F0-9]{16}$/.test(result.code))throw new Error("未能获取有效配对码，请重新生成。");
        code.textContent="一次性配对码 "+result.code+"，5 分钟内有效。";
        const current=code.textContent;
        setTimeout(()=>{if(code.textContent===current)code.textContent="配对码已过期，请刷新核对授权。";},300000);
      },true));
      buttons.append(button("撤销授权",async()=>{
        if(!await confirmAction("将立即中断工作站连接并作废配对码。请先在手机上接手正在进行的通话。确认撤销？"))return;
        code.textContent="";
        await perform("revoke",{});
      }));
      panel.append(buttons,code);
    }catch(e){state.textContent=e.message;}
  }
  function device(){
    const d=data.device;
    const b=box("工作手机与开发板","安卓手机通过 USB 连接 ESP32，并将系统电话音频路由到 Boyi Voice。");
    for(const [name,state] of [["设备认证配置",d.configured],["安卓手机与 USB 通信",d.connected],["蓝牙免提",d.bluetooth],["短信权限与默认卡",d.sms_ready],["实时语音配置",d.speech],["录音加密配置",d.storage]]){
      b.append(row(strong(name),badge(state?"已就绪":"未就绪",state?"v-good":"v-warn")));
    }
    b.append(p(d.rate?"当前通话采样率 "+d.rate+" Hz":"当前没有蓝牙通话音频"));
    if(roles.device)b.append(actions(button("检查线路",async()=>{await api("check");await new Promise(ok=>setTimeout(ok,1000));await refresh();},true)));
    if(roles.device)workstation();
    const stop=box("停止联系名单","已屏蔽的号码不再自动拨号或发送短信。");
    for(const x of data.blocked)stop.append(row(strong(x.phone),p(x.reason),p(stamp(x.created))));
    if(!data.blocked.length)stop.append(p("暂无屏蔽记录"));
  }
  function settings(){
    const b=box("线路及通知策略","使用北京时间。外呼与短信默认关闭，开启后仍须人工勾选名单并确认。");
    const fields={},grid=el("div","v-grid");
    const accountLabel=el("label","v-fill","业务账号");
    const account=el("select");
    account.disabled=true;
    account.add(new Option(data.config.account||"未绑定",""));
    accountLabel.append(account);grid.append(accountLabel);
    if(roles.device){
      const selected=data.config.account;
      account.options[0].text="正在读取系统账号…";
      api("accounts").then(({accounts})=>{
        if(!account.isConnected)return;
        account.replaceChildren(new Option("不绑定，暂停名单生成",""));
        for(const a of accounts)account.add(new Option(a.name+" · "+a.id,a.id));
        if(selected&&!accounts.some(a=>a.id===selected))account.add(new Option("原账号已不可用，请重新选择",selected));
        account.value=selected||"";account.disabled=false;
      }).catch(()=>{account.options[0].text="账号列表不可用";warn("系统账号读取失败，请刷新后再设置通知账号。");});
    }
    for(const [key,name] of Object.entries({notify_id:"提醒员工的飞书 Open ID",generate:"生成时间（逗号分隔）",windows:"允许联系时段（逗号分隔）",limit:"每日联系号码上限（1–50）",wait_seconds:"人工等待秒数（5–60）",retain_days:"新录音保存天数（1–365）",incoming:"启用自动接听",outbound:"允许人工确认后外呼",sms:"允许本机短信"})){
      const value=data.config[key],type=typeof value==="boolean"?"checkbox":typeof value==="number"?"number":"text";
      const x=field(name,Array.isArray(value)?value.join(", "):value,type,!roles.device);
      grid.append(x.label);fields[key]=x.input;
    }
    b.append(grid);grid.oninput=()=>{dirty=true;};
    if(roles.device)b.append(actions(button("保存设置",async()=>{
      if(account.disabled)throw new Error("请等系统账号加载完成后保存。");
      const config={account:account.value};
      for(const [key,x] of Object.entries(fields)){
        config[key]=x.type==="checkbox"?x.checked:x.type==="number"?Number(x.value):Array.isArray(data.config[key])?x.value.split(/[,，]/).map(t=>t.trim()).filter(Boolean):x.value.trim();
      }
      await perform("settings",{config,revision:data.revision},"保存后新策略立即生效，正在执行的批次将暂停。确认保存？");
    },true)));
  }
  function draw(){
    for(const url of urls)URL.revokeObjectURL(url);
    urls.clear();labControls=null;body.replaceChildren();line(data.device);warn(data.device.warning);
    $("gates").textContent=["incoming","outbound","sms"].map((key,i)=>["自动接听","外呼","短信"][i]+(data.config[key]?"已开":"已关")).join(" · ");
    const pages={home:showHome,batches:showBatches,sessions,incoming:()=>calls(data.calls.filter(c=>["TRIAL","IN"].includes(c.direction)),"最近来电"),
      tasks:()=>calls(data.calls.filter(c=>c.todo),"人工跟进",true),book:()=>book(),device,settings};
    pages[view]();
  }
  async function refresh(){
    const id=++refreshId;
    const next=location.hash.slice(1);
    view=Array.from(root.querySelectorAll("[data-view]")).some(a=>a.dataset.view===next)?next:"home";
    for(const a of root.querySelectorAll("[data-view]")){
      if(a.dataset.view===view)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current");
    }
    try{
      const result=await api("status",{bill:view==="sessions"?query:""});
      if(id!==refreshId)return;
      data=result;dirty=false;draw();
    }catch(e){
      if(id!==refreshId)return;
      data=null;labControls=null;labStatus(null);body.replaceChildren();$("device").textContent="状态未知";$("gates").textContent="";warn(e.message);
    }
  }
  $("refresh").onclick=()=>use(async()=>{if(!dirty||await confirmAction("刷新会放弃未保存的编辑，继续？"))await refresh();});
  if($("preview"))$("preview").onclick=()=>use(async()=>{
    if(dirty&&!await confirmAction("生成名单会离开本页并放弃未保存的编辑，继续？"))return;
    await api("preview");location.hash="batches";await refresh();
  });
  window.addEventListener("hashchange",()=>{if(root.isConnected)refresh();});
  let ticks=0;
  const timer=setInterval(async()=>{
    if(!root.isConnected){clearInterval(timer);return;}
    if(document.hidden||busy||!data||signalPending)return;
    const id=refreshId,snapshot=data;
    signalPending=true;
    try{
      const signal=await api("signal",{},AbortSignal.timeout(6000));
      if(id!==refreshId||snapshot!==data)return;
      line(signal);
      if(["home","tasks","incoming","batches"].includes(view)&&++ticks%4===0&&!root.querySelector("details[open],input:checked,:focus-within"))await refresh();
    }catch(e){
      if(id!==refreshId||snapshot!==data)return;
      data.device.lab=null;
      labStatus(null);
      $("device").textContent="无法获取线路状态";
      const station=body.querySelector("[data-workstation]");
      if(station)station.textContent="连接状态未知";
    }finally{signalPending=false;}
  },2500);
  refresh();
})();
