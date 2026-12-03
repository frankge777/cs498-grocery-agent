#!/usr/bin/env python3
"""Render a self-contained experiment report and a native side-panel view."""
import argparse
import json
from pathlib import Path


HTML = r'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>模型与购物流程对比</title>
<style>
body{margin:0;background:#f6f7f8;color:#182127;font:16px/1.65 system-ui,-apple-system,sans-serif}main{max-width:1120px;margin:44px auto;padding:0 28px 60px}h1{font-size:28px;margin:8px 0}h2{font-size:21px;margin:30px 0 12px}h3{font-size:17px}p{margin:9px 0}.muted{color:#617079;font-size:14px}.notice{padding:18px 22px;background:#fff3d9;border-left:4px solid #b98112;margin:24px 0}.surface{background:white;border:1px solid #dde2e5;padding:22px;margin:16px 0}table{width:100%;border-collapse:collapse;font-size:14px}th,td{padding:11px 12px;text-align:left;border-bottom:1px solid #e1e6e8;vertical-align:top}th{font-weight:600;color:#52626c}.scroll{overflow-x:auto}button{font:inherit;border:1px solid #c8d1d6;background:white;color:#22333c;padding:7px 14px;cursor:pointer;margin:3px}button.active{background:#244b68;color:white;border-color:#244b68}.bar{display:grid;grid-template-columns:170px 1fr 100px;gap:16px;align-items:center;margin:18px 0}.track{height:25px;background:#e8edef}.fill{height:100%;background:#476b88}.axis{margin-left:186px;display:flex;justify-content:space-between;font-size:12px;color:#617079}.pair{margin:12px 0}small{font-size:12px}.ok{color:#27613b}.bad{color:#9a3329}details{margin:10px 0}summary{cursor:pointer}pre{white-space:pre-wrap;word-break:break-word;font-size:12px}a{color:#244b68}.summary{font-size:19px;font-weight:600}footer{margin-top:30px;font-size:13px;color:#617079}@media(max-width:700px){main{padding:0 14px}.bar{grid-template-columns:100px 1fr 65px;gap:8px}.axis{margin-left:108px}h1{font-size:24px}}
</style><main><p class="muted">KROGER FROZEN DEVELOPMENT SET · CLI JSON INFERENCE</p>
<h1>gpt-5.6-luna：购物流程与 baseline 对比</h1><p id="scope"></p>
<div class="notice" id="protocol-note"><strong>两种协议，分别解释。</strong><br>Intent-grounded v1、ReAct、Direct FC 属于原有同协议组。Recommended v2 多了包装数量回答和整篮确认，不能用它的原始成功率直接证明架构优于 ReAct。本次使用已有开发集，每条仅运行一次。</div>
<h2>同协议组：主集任务成功率</h2><p class="muted">横轴：成功率（%）；纵轴：流程。基础设施故障单独列出，不隐藏未评分条数。</p><div class="surface" id="bars"></div>
<div class="scroll"><table><thead><tr><th>流程</th><th>成功 / 已评分</th><th>成功率</th><th>最终违规条数</th><th>模型调用 / 条</th><th>工具调用 / 条</th><th>基础设施故障</th></tr></thead><tbody id="metrics"></tbody></table></div>
<h2 id="pair-title">配对差异：Intent-grounded v1 − baseline</h2><div id="pairs"></div><p class="muted">95% 区间按整个场景重采样；同一场景的不同表述不作为完全独立样本。一次运行不反映跨运行稳定性。</p>
<section id="rec-section"><h2>独立交互协议：Recommended v2</h2><div class="surface" id="recommended"></div></section>
<h2>逐项查看失败与暂停</h2><div id="buttons"></div><div id="failures"></div>
<h2>表达方式和任务类别</h2><div id="breakdown"></div>
<h2>运行审计</h2><p id="audit"></p><h2>解释限制</h2><ul id="limits"></ul><footer>来源：本地保存的 trials.jsonl、trajectories.jsonl、summary.json 和 manifest.json。模型费用不可核对，保持未知。图表来自真实运行数据，无预填成绩。</footer>
</main><script>const D=__DATA__; const shared=D.interaction_protocol==='shared-shopper-v1';
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));const pct=x=>x==null?'—':(x*100).toFixed(1)+'%';const fmt=x=>x==null?'—':Number(x).toFixed(2);const get=id=>document.getElementById(id);
get('scope').textContent=`${D.total_trials} 条计划运行 · ${D.model.model} · reasoning=${D.model.reasoning_effort} · ${D.model.protocol} · 每个实例 ${D.runs_per_instance} 次`;
if(shared){get('protocol-note').textContent='统一交互协议：四个方案使用相同的商品、原始目标评分、模拟用户决策规则和环境上限。各自的控制流程与内部轮次限制保留。本次为开发集单次运行，不与旧协议成绩混用。';get('pair-title').textContent='配对差异：Recommended v2 − baseline';get('rec-section').hidden=true;}
get('bars').innerHTML=D.agents.filter(a=>a.group!=='separate_interaction'&&a.n_scored).map(a=>`<div class="bar"><span>${esc(a.label)}</span><div class="track"><div class="fill" style="width:${a.macro_success*100}%"></div></div><strong>${pct(a.macro_success)}</strong></div>`).join('')+'<div class="axis"><span>0%</span><span>50%</span><span>100%</span></div>';
get('metrics').innerHTML=D.agents.filter(a=>a.group!=='separate_interaction').map(a=>`<tr><td>${esc(a.label)}</td><td>${a.successes} / ${a.n_scored}</td><td>${pct(a.macro_success)}</td><td>${a.hard_violation_episodes}</td><td>${fmt(a.efficiency.model_calls)}</td><td>${fmt(a.efficiency.tool_calls)}</td><td>${a.n_infra_failures} / ${a.n_trials}</td></tr>`).join('');
get('pairs').innerHTML=D.matched_comparisons.map(p=>`<p class="pair">对比 ${esc(D.agents.find(a=>a.id===p.b).label)}：${fmt(p.mean_difference*100)} 个百分点；95% 区间 [${p.ci95.map(x=>fmt(x*100)).join(', ')}]；配对实例 ${p.n_paired_instances} 条。</p>`).join('');
get('audit').textContent=`保留 ${D.attempts_audit.total_attempts} 次尝试记录，其中 ${D.attempts_audit.infrastructure_retries} 次为连接故障补跑。已计分的失败任务不重跑；使用首个有效计分结果。最终未评分故障为 ${D.agents.reduce((n,a)=>n+a.n_infra_failures,0)} 条。`;
const r=D.agents.find(a=>a.id==='recommended');get('recommended').innerHTML=`<p class="summary">${r.successes} / ${r.n_scored}，${pct(r.macro_success)}</p><p>最终硬约束违规 ${r.hard_violation_episodes} 条；基础设施故障 ${r.n_infra_failures} / ${r.n_trials} 条。</p><p>每条平均 ${fmt(r.efficiency.model_calls)} 次模型调用、${fmt(r.efficiency.tool_calls)} 次工具调用。</p><p class="muted">模拟用户按独立数量档案回答，默认接受草稿；这不是无人干预购买或真实用户满意度测试。</p>`;
const limits=['当前开发集，不能当作未见任务的泛化成绩。','耗时包含 CLI 连接与不同执行并发，不是受控延迟测试。','每条仅运行一次，尚未验证跨运行稳定性。','CLI 的 JSON 动作编码不是原生 API function calling。',shared?'本轮共享问答能力；控制器仍有不同的内部轮次与执行方式。':'Recommended v2 的交互协议不同，不能直接与 ReAct 排名。','硬约束违规只按最终购物车检查，不代表全程没有违规尝试。','CLI 不提供可核对的 API 单价，因此不报告虚构美元成本。'];get('limits').innerHTML=limits.map(x=>`<li>${esc(x)}</li>`).join('');
function choose(id){const a=D.agents.find(x=>x.id===id);get('buttons').innerHTML=D.agents.map(x=>`<button class="${x.id===id?'active':''}" data-id="${esc(x.id)}">${esc(x.label)} · ${x.failures.length} 条</button>`).join('');document.querySelectorAll('button[data-id]').forEach(b=>b.onclick=()=>choose(b.dataset.id));get('failures').innerHTML=a.failures.length?`<div class="scroll"><table><thead><tr><th>任务 / 表述</th><th>停止原因</th><th>未通过条件</th></tr></thead><tbody>${a.failures.map(f=>`<tr><td>${esc(f.scenario_id)} / ${esc(f.variant)}<details><summary>${esc(f.title)}</summary><p>${esc(f.request)}</p><pre>${esc(JSON.stringify(f.context,null,2))}</pre><p>数量解释及待确认问题</p><pre>${esc(JSON.stringify(f.quantity_reviews,null,2))}</pre><p>最终购物车</p><pre>${esc(JSON.stringify(f.final_cart,null,2))}</pre></details></td><td>${esc(f.stop_reason||f.termination)}${f.quantity_error?'<br>'+esc(f.quantity_error):''}${f.error?'<br>'+esc(f.error):''}${f.shopper_error?'<br>'+esc(f.shopper_error):''}</td><td>${f.failed_predicates.map(p=>esc(p.id)+': '+esc(p.detail)).join('<br>')}</td></tr>`).join('')}</tbody></table></div>`:'';let keys=[...new Set(D.agents.flatMap(x=>Object.keys(x.by_category)))];get('breakdown').innerHTML=`<div class="scroll"><table><thead><tr><th>流程</th><th>high</th><th>medium</th><th>low</th>${keys.map(k=>'<th>'+esc(k)+'</th>').join('')}</tr></thead><tbody>${D.agents.map(x=>`<tr><td>${esc(x.label)}</td>${['high','medium','low'].map(k=>'<td>'+pct(x.by_variant[k])+'</td>').join('')}${keys.map(k=>'<td>'+pct(x.by_category[k])+'</td>').join('')}</tr>`).join('')}</tbody></table></div>`;}
choose(shared?'recommended':'ours');</script></html>'''

CANVAS = r'''import {useState,useHostTheme,Stack,Row,H1,H2,Text,Callout,Table,BarChart,Button,Divider} from "cursor/canvas";
const D:any=__DATA__;
const pct=(v:any)=>v==null?"—":(v*100).toFixed(1)+"%";
const fmt=(v:any)=>v==null?"—":Number(v).toFixed(2);
export default function ModelComparison(){const t=useHostTheme();const [id,setId]=useState(D.interaction_protocol==="shared-shopper-v1"?"recommended":"ours");const shared=D.interaction_protocol==="shared-shopper-v1";const legacy=D.agents.filter((a:any)=>a.group!=="separate_interaction");const a=D.agents.find((x:any)=>x.id===id);const r=D.agents.find((x:any)=>x.id==="recommended");return <Stack gap={18} style={{padding:24,maxWidth:1120,margin:"0 auto",color:t.text.primary}}>
<H1>gpt-5.6-luna：购物流程对比实验</H1><Text tone="secondary">{D.total_trials} 条计划运行 · reasoning low · {D.model.protocol} · 每条一次 · 固定 Kroger 开发集</Text>
<Callout tone="warning" title={shared?"统一交互协议，保留不同控制器设计":"同协议结果与新版交互结果分别解释"}>{shared?"四个方案共享问答能力、用户规则和环境上限；内部控制流程及轮次保留。这是开发集单次运行，不能与旧协议原始成绩混用。":"Recommended v2 额外获得数量回答和购物篮确认，不能直接用其原始成功率证明优于 ReAct。"} 此开发集不是 held-out 测试。</Callout>
<H2>同协议组主集成功率（%）</H2><Text tone="secondary">横轴：流程；纵轴：成功率（%）。来源：本次保存的 summary.json。</Text><BarChart categories={legacy.filter((x:any)=>x.n_scored).map((x:any)=>x.label)} series={[{name:"主集成功率",data:legacy.filter((x:any)=>x.n_scored).map((x:any)=>x.macro_success*100),tone:"info"}]} yMin={0} yMax={100} height={240} valueSuffix="%" showValues/>
<Table headers={["流程","成功 / 评分","成功率","最终违规","模型调用 / 条","工具调用 / 条","基础设施故障"]} rows={legacy.map((x:any)=>[x.label,x.successes+" / "+x.n_scored,pct(x.macro_success),x.hard_violation_episodes,fmt(x.efficiency.model_calls),fmt(x.efficiency.tool_calls),x.n_infra_failures+" / "+x.n_trials])}/>
<H2>{shared?"Recommended v2 与 baseline 的配对差异":"Intent-grounded v1 与 baseline 的配对差异"}</H2>{D.matched_comparisons.map((p:any)=><Text key={p.b}>对比 {p.b}：{fmt(p.mean_difference*100)} 个百分点；95% 区间 [{p.ci95.map((v:number)=>fmt(v*100)).join(", ")}]；{p.n_paired_instances} 条配对实例。</Text>)}<Text tone="secondary">按整个场景重采样；一次运行不能量化跨运行可靠性。</Text><Divider/>
{!shared&&<><H2>Recommended v2：独立交互协议</H2><Text>{r.successes} / {r.n_scored}，{pct(r.macro_success)}；最终违规 {r.hard_violation_episodes} 条；基础设施故障 {r.n_infra_failures} / {r.n_trials}。</Text><Text tone="secondary">模拟用户回答数量并接受草稿；平均模型调用 {fmt(r.efficiency.model_calls)} 次、工具调用 {fmt(r.efficiency.tool_calls)} 次。不是无人干预购买。</Text><Divider/></>}
<H2>查看具体失败与暂停</H2><Row wrap gap={8}>{D.agents.map((x:any)=><Button key={x.id} variant={id===x.id?"primary":"secondary"} onClick={()=>setId(x.id)}>{x.label} · {x.failures.length}</Button>)}</Row>{a.failures.length>0&&<Table headers={["任务","表述","用户要求","停止原因","未通过条件"]} rows={a.failures.map((f:any)=>[f.scenario_id,f.variant,f.request,f.stop_reason||f.termination,f.failed_predicates.map((p:any)=>p.id+": "+p.detail).join("; ")])}/>}
<Text tone="secondary">尝试记录 {D.attempts_audit.total_attempts} 条，基础设施补跑 {D.attempts_audit.infrastructure_retries} 条；已计分失败不补跑，保留首个有效计分结果。</Text><H2>表达方式分组</H2><Table headers={["流程","high","medium","low"]} rows={D.agents.map((x:any)=>[x.label,...["high","medium","low"].map(v=>pct(x.by_variant[v]))])}/>
<Text tone="secondary">来源：{D.source_directory}。CLI JSON 动作编码，不是原生 API 工具调用；费用未知。违规只检查最终购物车。全部轨迹和数据、源码哈希另存于结果目录。</Text></Stack>}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--html", type=Path, required=True)
    parser.add_argument("--canvas", type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text())
    embedded = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    args.html.write_text(HTML.replace("__DATA__", embedded))
    if args.canvas:
        args.canvas.write_text(CANVAS.replace("__DATA__", embedded))
    print(args.html)


if __name__ == "__main__":
    main()
