// Deterministic exhibition fixtures. Never ingested into production telemetry.
export const DEMO_SOURCE = "DEMO_ONLY";
export const species = [
  { id:"eel", name:"黄鳝", site:"aquaculture", pond:"黄鳝 A01 池", phase:"成鱼养殖", note:"企业参数草稿 · 单位按 mg/L 演示，待现场核验", focus:"ph", source:"用户提供：pH 6.5–8.0，最佳 7–7.5", metrics:[
    {key:"temp",name:"水温",unit:"℃",value:28,min:26,max:30},
    {key:"ph",name:"pH",unit:"",value:7.3,min:6.5,max:8,idealMin:7,idealMax:7.5},
    {key:"do",name:"溶解氧",unit:"mg/L",value:5.6,min:5},
    {key:"tan",name:"氨氮",unit:"mg/L",value:0.32,max:1},
    {key:"nitrite",name:"亚硝酸盐",unit:"mg/L",value:0.08,max:0.5}],
    values:[7.3,7.4,8.1,8.2,8.3,8.4,7.7,7.6,7.4],criticalMax:8.4,
    advice:"先用校准仪器复测 pH，同时检查水温与氨氮变化，记录投喂和换水情况。" },
  { id:"pompano",name:"黄特鲳",site:"yangjiang",pond:"黄特鲳 B02 网箱",phase:"海水养殖",note:"按卵形鲳鲹演示 · 学名及生产阈值待确认",focus:"do",source:"展演阈值：溶氧 ≥5 mg/L；不作为已审核鱼种标准",metrics:[
    {key:"temp",name:"水温",unit:"℃",value:27,min:24,max:30},
    {key:"ph",name:"pH",unit:"",value:8,min:7.5,max:8.5},
    {key:"do",name:"溶解氧",unit:"mg/L",value:6.2,min:5},
    {key:"salinity",name:"盐度",unit:"‰",value:25,min:20,max:30},
    {key:"tan",name:"氨氮",unit:"mg/L",value:0.16,max:0.5}],
    values:[6.2,6.0,4.9,4.7,4.4,3.4,5.3,5.5,5.8],criticalMin:3.5,
    advice:"复测溶氧，巡查鱼群活动和水体交换，确认供氧设施状态，并安排连续复测。" },
  { id:"mandarin",name:"鳜鱼",site:"aquaculture",pond:"鳜鱼 C03 池",phase:"池塘养殖",note:"参考地方池塘规程 · 发布前核对基地适用性",focus:"do",source:"DB3406/T 020—2023：池塘溶氧 ≥6 mg/L；严重线为展演参数",url:"https://amr.huaibei.gov.cn/group3/M00/02/0D/CqETMmWNHZ2AZvcNAAdMG3VVdXA324.pdf",metrics:[
    {key:"temp",name:"水温",unit:"℃",value:27,min:24,max:30},
    {key:"ph",name:"pH",unit:"",value:7.4,min:6.5,max:8.5},
    {key:"do",name:"溶解氧",unit:"mg/L",value:7.1,min:6},
    {key:"tan",name:"氨氮",unit:"mg/L",value:0.12,max:0.5},
    {key:"nitrite",name:"亚硝酸盐",unit:"mg/L",value:0.04,max:0.1}],
    values:[7.1,6.8,5.8,5.5,5.1,4.2,6.3,6.5,6.8],criticalMin:4.5,
    advice:"优先复测溶氧并巡查鱼群，确认增氧设备可用；处置后持续观察读数恢复情况。" },
  { id:"mahseer",name:"忘不了鱼",site:"guilin",pond:"忘不了鱼 D01 池",phase:"养殖展示",note:"按似野结鱼演示 · 专用品种规则待审核",focus:"temp",source:"展演阈值：水温 24–30℃；不是国家标准或养殖指导",metrics:[
    {key:"temp",name:"水温",unit:"℃",value:27,min:24,max:30},
    {key:"ph",name:"pH",unit:"",value:7.2,min:6.5,max:8},
    {key:"do",name:"溶解氧",unit:"mg/L",value:6.5,min:5},
    {key:"tan",name:"氨氮",unit:"mg/L",value:0.15,max:0.5},
    {key:"nitrite",name:"亚硝酸盐",unit:"mg/L",value:0.03,max:0.1}],
    values:[27,28,30.4,30.8,31.2,32.2,29.5,29.2,28.7],criticalMax:32,
    advice:"先确认物种与适用温度范围，再复测水温，检查遮阴、供水及近期温度变化。" }
];
export const stages = [
  {id:"normal",label:"正常",end:1}, {id:"candidate",label:"首次超限",end:2},
  {id:"active",label:"持续预警",end:4}, {id:"critical",label:"严重升级",end:5},
  {id:"recovering",label:"恢复观察",end:6}, {id:"recovered",label:"稳定恢复",end:8},
  {id:"stale",label:"采样中断",end:4,stale:true}
];
export function readingsFor(fish,end){
  return fish.values.slice(0,end+1).map((value,i)=>({id:`${fish.id}-${i}`,at:i*5*60_000,value,quality:"GOOD",source:DEMO_SOURCE,unit:fish.metrics.find(m=>m.key===fish.focus).unit}));
}
