'use strict';
// No simulated records ever enter office calls.
function demoRun() {
  const seed = [
    ['6832','示例建材市场 3 栋','五金配件',5,5,true,111.468,27.24],
    ['5076','示例工业园 2 号门','机械配件',5,3,false,111.481,27.232],
    ['2190','示例五金城东门','日用品',2,2,false,111.459,27.226],
    ['3147','示例家具城 A 座','平板家具',1,1,true,111.452,27.241],
    ['3891','示例五金城东门','配件',3,3,false,111.459,27.226],
    ['5012','示例仓库北门','灯具',4,4,false,111.47,27.212],
  ];
  const examples = [
    ['王师傅','45.5','60.00','120.00'],['李经理','128','0.00','0.00'],
    ['黄女士','25.75','0.00','68.50'],['张先生','63','25.00','0.00'],
    ['陈女士','13.5',null,'0.00'],['周师傅',null,'0.00',null]
  ];
  return {profile:'demo', name:'体验司机', rows:seed.map(([id,address,goods,total,arrived,receipt,lng,lat],i) => {
    const [recipient,weight,pay,cod]=examples[i];
    return {no:'R0000000'+id,address,goods,total,arrived,receipt,lng,lat,owner:'',print:'',proof:false,version:1,
      problems:i===0?[
        {type:'预约派送',registered:'今天 10:20',site:'示例东城站',noticeSite:'示例大祥站',registrar:'示例客服',
          reason:'收货人要求下午三点后送达，请提前电话联系。',status:'未处理完毕'},
        {type:'地址核实',registered:'今天 09:10',site:'示例大祥站',noticeSite:'示例东城站',
          reason:'请确认收货入口。',reply:'已确认从市场东门进入。',replied:'今天 09:35',status:'已处理完毕'}
      ]:i===5?null:[],problemError:i===5,
      sender:'示例陈师傅',senderPhones:['1000001'+id],senderSite:'示例东城站',senderSitePhones:i===5?[]:['0000002'+id],
      recipient,phone:'1000000'+id,phoneHint:'尾号 '+id,weight,method:'派送',pay,cod};
  })};
}
function matchCode(text, rows) {
  const code = text.trim().toUpperCase();
  if (!/^[A-Z0-9-]{5,40}$/.test(code) || code.startsWith('H')) return null;
  const candidates = rows.filter(r => r.no === code ||
    (code.length === r.no.length + 4 && code.startsWith(r.no) && /^\d{4}$/.test(code.slice(-4))));
  return candidates.length === 1 ? candidates[0] : null;
}
const complete = r => Number.isInteger(r.total) && r.total > 0 && r.arrived === r.total;
const point = r => Number.isFinite(r.lng) && Number.isFinite(r.lat) && r.lng > 0 && r.lat > 0 &&
  r.lng <= 180 && r.lat <= 90;
const hasAddress = r => !!r.address?.trim() && r.address.trim()!=='地址待核';
const stopAddress = r => hasAddress(r) ? r.address.trim().replace(/\s+/g,' ') : '';
function stops(rows, first) {
  const groups = new Map();
  for (const r of rows) {
    // Missing addresses must not merge unrelated parcels. Keep building and unit numbers intact.
    const key = hasAddress(r) ? 'address:'+stopAddress(r) : 'bill:'+r.no;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
  }
  const todo = [...groups.values()];
  for (const group of todo) {
    const known=group.filter(point);
    if (!known.length) continue;
    // Use one unambiguous coordinate per address. A conflict should invite an address search.
    const first=known[0];
    if (known.some(r=>r.lng!==first.lng || r.lat!==first.lat)) {
      group[0]={...group[0],lng:null,lat:null,conflictingPoint:true};
    } else if (!point(group[0])) {
      const index=group.indexOf(first);
      [group[0],group[index]]=[group[index],group[0]];
    }
  }
  let start = todo.findIndex(g => g.some(r => r.no === first));
  if(start<0) start=todo.findIndex(g=>point(g[0]));
  const route = todo.splice(start < 0 ? 0 : start, 1);
  // A spatial suggestion only. Keep unknown positions, never invent a road distance or ETA.
  while (todo.length) {
    const last = route[route.length - 1][0];
    const d2 = ([r]) => !point(r) ? Infinity : !point(last) ? 0 :
      ((r.lng-last.lng)*Math.cos(last.lat*Math.PI/180))**2 + (r.lat-last.lat)**2;
    let best = 0;
    for (let i=1; i<todo.length; i++) if (d2(todo[i]) < d2(todo[best])) best=i;
    route.push(todo.splice(best,1)[0]);
  }
  return route;
}
function amapMarkers(rows) {
  if (!rows.length || rows.length>10 || !rows.every(point)) throw Error('请检查地图点位');
  const label=(r,i)=>'第'+(r.stopNumber||i+1)+'站';
  if (rows.length===1) {
    const r=rows[0];
    return 'https://uri.amap.com/marker?position='+r.lng+','+r.lat+'&name='+encodeURIComponent(label(r,0))+'&src=boyi';
  }
  return 'https://uri.amap.com/marker?markers='+encodeURIComponent(rows.map((r,i)=>
    [r.lng,r.lat,label(r,i)].join(',')).join('|'))+'&src=boyi&callnative=0';
}
function amapUrl(rows) {
  if (rows.length!==1) return amapMarkers(rows);
  const r=rows[0];
  if (point(r)) return 'https://uri.amap.com/navigation?to='+encodeURIComponent([r.lng,r.lat,'送货点'].join(','))+'&mode=car&coordinate=gaode&src=boyi&callnative=1';
  if (!hasAddress(r)) throw Error('地址待核，请联系办公室');
  return 'https://uri.amap.com/search?keyword='+encodeURIComponent(r.address)+'&city='+encodeURIComponent('邵阳')+'&src=boyi&callnative=1';
}
if (typeof module !== 'undefined') module.exports={demoRun,matchCode,complete,stops,amapUrl,amapMarkers};
