// INB-02: the Gmail warning in the sidebar, Inbox and Coverage. Actual React
// components, fictional API replies, no browser.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import Module, {createRequire} from "node:module";
import {fileURLToPath} from "node:url";
import {test} from "node:test";
import ts from "typescript";
import React, {act} from "react";
import {createRoot} from "react-dom/client";
import {renderToStaticMarkup} from "react-dom/server";
import {parseHTML} from "linkedom";

const nodeRequire=createRequire(import.meta.url);
const sourceRoot=fileURLToPath(new URL("../src",import.meta.url));
const cache=new Map();
let read,send,serverRead;
let refreshes=0;
let notifications=0;
const app={refreshMarks:async()=>{refreshes++;},settleMarks:()=>{notifications++;},toast:()=>{},tz:"America/Los_Angeles",marks:{applications_total:0}};
let projectionRefreshes=0;
let pathname="/app/analytics";
const router={replace:()=>{},refresh:()=>{projectionRefreshes++;}};
const params=new URLSearchParams();
const passthrough=({children})=>React.createElement("div",null,children);
const mocks={
  "server-only":{},
  "next/navigation":{useRouter:()=>router,useSearchParams:()=>params,usePathname:()=>pathname},
  "next/link":{__esModule:true,default:({href,children,className,title})=>React.createElement("a",{href,className,title},children)},
  "next/image":{__esModule:true,default:()=>null},
  "next/form":{__esModule:true,default:({children,...props})=>React.createElement("form",props,children)},
  "@/lib/client":{getJson:(...args)=>read(...args),sendJson:(...args)=>send(...args),RequestError:class extends Error{}},
  "@/components/shell/AppProvider":{useApp:()=>app,AppProvider:passthrough},
  "@/components/shell/ScrollArea":{ScrollArea:passthrough},
  "@/components/analytics/AnalyticsRefresh":{AnalyticsRefresh:()=>null},
  "@/lib/api":{apiGetOr:(...args)=>serverRead(...args),authStatus:async()=>({signed_in:true})},
  "@/lib/prefs":{getPrefs:async()=>({tz:"America/Los_Angeles"}),getPrevVisit:async()=>null},
  "@/components/analytics/AnalyticsView":{AnalyticsView:()=>React.createElement("h1",null,"Fictional Analytics")},
  "@/components/shell/AnswersDock":{AnswersDock:()=>null},
  "@/components/shell/NavigationState":{NavigationState:()=>null},
  "@/components/shell/Topbar":{Topbar:()=>null,MobileBar:()=>null},
};
function load(filename){
  if(cache.has(filename))return cache.get(filename).exports;
  const mod={exports:{}};cache.set(filename,mod);
  const output=ts.transpileModule(fs.readFileSync(filename,"utf8"),{compilerOptions:{module:ts.ModuleKind.CommonJS,esModuleInterop:true,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2020}}).outputText;
  const requireSource=name=>{
    if(mocks[name])return mocks[name];
    if(name.endsWith(".css"))return {};
    if(name.startsWith("@/")||name.startsWith(".")){
      const base=name.startsWith("@/")?path.join(sourceRoot,name.slice(2)):path.resolve(path.dirname(filename),name);
      // Relative and alias imports must meet the same mocked server boundary.
      const alias="@/"+path.relative(sourceRoot,base).split(path.sep).join("/");
      if(mocks[alias])return mocks[alias];
      const found=[base+".ts",base+".tsx"].find(fs.existsSync);
      return found?load(found):createRequire(filename)(name);
    }
    return nodeRequire(name);
  };
  vm.runInThisContext(Module.wrap(output),{filename})(mod.exports,requireSource,mod,filename,path.dirname(filename));
  return mod.exports;
}
async function mounted(element,run){
  const {window}=parseHTML("<html><body><div id='root'></div></body></html>");
  const original=new Map(["window","document","HTMLElement","Node","Event","IS_REACT_ACT_ENVIRONMENT"].map(key=>[key,globalThis[key]]));
  Object.assign(globalThis,{window,document:window.document,HTMLElement:window.HTMLElement,Node:window.Node,Event:window.Event,IS_REACT_ACT_ENVIRONMENT:true});
  Object.defineProperty(window.document,"visibilityState",{value:"visible",configurable:true});
  window.matchMedia=()=>({matches:false});
  const container=window.document.getElementById("root");
  const root=createRoot(container);
  try{
    await act(async()=>{root.render(element);});
    await run(container,window,root);
  }finally{
    await act(async()=>{root.unmount();});
    for(const [key,value] of original)if(value===undefined)delete globalThis[key];else globalThis[key]=value;
  }
}

const H=load(path.join(sourceRoot,"lib/gmailHealth.ts"));
const {InboxIntelligence}=load(path.join(sourceRoot,"components/inbox/InboxIntelligence.tsx"));
const {Sidebar}=load(path.join(sourceRoot,"components/shell/Sidebar.tsx"));
const {SourcesTab}=load(path.join(sourceRoot,"components/coverage/CoverageTabs.tsx"));

const NOW=Date.parse("2026-12-15T22:30:00Z");          // 2:30 PM Pacific
const AT="2026-12-15T21:57:00Z";                       // 1:57 PM Pacific
const TZ="America/Los_Angeles";
const health=(status,extra={})=>({status,attention:!["ok","manual","not_connected","not_set_up"].includes(status),
  tone:{ok:"ok",stopped:"stop",checks_stopped:"stop",failing:"warn",paused:"warn"}[status]??"off",last_good_check_at:AT,reason:null,...extra});
const PERMISSION="Google ended ACE's permission to read your email.";
const dash=/[—–]/;

test("every message names when Gmail last worked, in plain words and with no dashes",()=>{
  const stopped=H.gmailNotice(health("stopped",{reason:PERMISSION}),TZ,NOW);
  assert.equal(stopped.headline,"Gmail stopped after 1:57 PM");
  assert.match(stopped.detail,/^Google ended ACE's permission to read your email\. Job emails that arrived after 1:57 PM are not in ACE yet\./);
  assert.equal(stopped.meta,"Last good check: today, 1:57 PM.");
  assert.deepEqual([stopped.primary,stopped.secondary],["reconnect",null]);
  const quiet=H.gmailNotice(health("checks_stopped"),TZ,NOW);
  assert.equal(quiet.headline,"Gmail checks stopped at 1:57 PM");
  assert.deepEqual([quiet.primary,quiet.secondary],["check","reconnect"]);
  const failing=H.gmailNotice(health("failing"),TZ,NOW);
  assert.equal(failing.headline,"Gmail keeps failing to answer");
  assert.match(failing.detail,/ACE keeps trying by itself/);
  for(const status of ["ok","paused","manual","not_connected","not_set_up"])assert.equal(H.gmailNotice(health(status),TZ,NOW),null);
  const yesterday=H.gmailNotice(health("stopped",{last_good_check_at:"2026-12-14T21:57:00Z"}),TZ,NOW);
  assert.equal(yesterday.headline,"Gmail stopped after Dec 14, 1:57 PM");
  for(const value of [stopped,quiet,failing,yesterday])assert.doesNotMatch(JSON.stringify(value),dash);
});

test("the Coverage line and the sidebar label say the same thing in short",()=>{
  assert.deepEqual(H.gmailLine(health("stopped",{reason:PERMISSION}),TZ,NOW),{text:`Stopped after 1:57 PM: ${PERMISSION}`,link:"Reconnect in Inbox"});
  assert.equal(H.gmailLine(health("checks_stopped"),TZ,NOW).link,"Open Inbox");
  assert.match(H.gmailLine(health("failing"),TZ,NOW).text,/^Failing since 1:57 PM/);
  assert.deepEqual(H.gmailLine(health("paused"),TZ,NOW),{text:"Paused: ACE is not reading new email.",link:"Resume in Inbox"});
  assert.equal(H.gmailLine(health("ok",{last_good_check_at:"2026-12-15T22:28:00Z"}),TZ,NOW).text,"Checked 2 minutes ago");
  assert.equal(H.gmailLine(null,TZ,NOW).link,null);
  assert.equal(H.gmailDotLabel(health("ok")),null);
  assert.equal(H.gmailDotLabel(health("stopped")),"Gmail stopped: needs attention");
  assert.equal(H.gmailDotLabel(health("failing")),"Gmail keeps failing to answer");
});

function inbox({state="ready",status="ok",reason=null,fail=false}={}){
  const calls=[];
  const recent=new Date().toISOString();
  const old=new Date(Date.now()-30*60_000).toISOString();
  const connection={coverage:{days:0,scope:"job_mail",includes_spam_trash:false,gmail:3,in_ace:3,missing:0,complete:true,checked_at:recent},
    state,connected:true,available:true,email:"owner-fixture@example.test",last_synced_at:status==="ok"?recent:old,following_changes:true,
    auto_rejections:true,background_sync_enabled:true,last_error:state==="error"?"Gmail authorization is no longer valid. Reconnect Gmail.":null,
    health:health(status,{reason,last_good_check_at:status==="ok"?recent:old})};
  read=async route=>{
    if(route==="/api/inbox/connection")return {...connection};
    if(route==="/api/inbox/messages")return {items:[],total:0,has_more:false,view:"recruiting",latest_received_at:null,counts:{stored:3,needs_review:0,automatic:0,manual:0,reviewed:0,receipts:0,updates:0,stale:0}};
    if(route==="/api/inbox/applications"||route==="/api/inbox/events")return {items:[]};
    throw Error(`Unexpected fictional read ${route}`);
  };
  send=async(method,route)=>{calls.push(route);if(fail)throw Error("Fictional Google read failure");return {state:"ready",coverage:connection.coverage,counts:{},remaining:0,partial:false};};
  return calls;
}
const buttons=container=>[...container.querySelectorAll(".inbox-status button.btn")].map(b=>[b.textContent,b.className.includes("primary")]);

test("a failed grant shows when Gmail stopped, why, and one Reconnect button, and reads nothing",async()=>{
  const calls=inbox({state:"error",status:"stopped",reason:PERMISSION});
  await mounted(React.createElement(InboxIntelligence),async container=>{
    const status=container.querySelector(".inbox-status");
    assert.match(status.className,/s-stop/);
    assert.match(status.textContent,/Gmail stopped after/);
    assert.match(status.textContent,/Google ended ACE's permission to read your email\. Job emails that arrived after/);
    assert.match(status.textContent,/Last good check:/);
    assert.doesNotMatch(status.textContent,/Gmail needs attention/);
    assert.deepEqual(buttons(container),[["Reconnect Gmail",true]]);
    assert.doesNotMatch(status.textContent,/Resume sync/);
    assert.match(status.textContent,/Disconnect/);
    assert.deepEqual(calls,[]);
  });
});

test("checks that stopped try once on open, and a failed try keeps Check now and Reconnect",async()=>{
  const calls=inbox({status:"checks_stopped",fail:true});
  await mounted(React.createElement(InboxIntelligence),async container=>{
    assert.equal(calls[0],"/api/inbox/sync");
    const status=container.querySelector(".inbox-status");
    assert.match(status.textContent,/Gmail checks stopped at/);
    assert.match(status.textContent,/The last try failed: Fictional Google read failure/);
    assert.deepEqual(buttons(container),[["Check now",true],["Reconnect Gmail",false]]);
    const before=calls.length;
    await act(async()=>{container.querySelector(".inbox-status button.btn.primary").dispatchEvent(new window.Event("click",{bubbles:true}));});
    assert.equal(calls.length,before+1);
  });
});

test("errors that keep coming are a softer amber warning",async()=>{
  inbox({status:"failing",fail:true});
  await mounted(React.createElement(InboxIntelligence),async container=>{
    const status=container.querySelector(".inbox-status");
    assert.match(status.className,/s-warn/);
    assert.match(status.textContent,/Gmail keeps failing to answer/);
    assert.deepEqual(buttons(container),[["Check now",true]]);
  });
});

test("a healthy connection keeps today's Inbox line",async()=>{
  inbox();
  await mounted(React.createElement(InboxIntelligence),async container=>{
    assert.match(container.querySelector(".inbox-status").textContent,/Job-mail check complete/);
    assert.equal(container.querySelectorAll(".inbox-status.is-gmail").length,0);
  });
});

const sidebar=gmail=>React.createElement(Sidebar,{counts:{},displayName:"Owner Fixture",email:null,avatarUpdatedAt:null,gmail});

test("the sidebar shows a dot on Inbox Intelligence only while Gmail needs attention",()=>{
  const stopped=parseHTML(`<div>${renderToStaticMarkup(sidebar(health("stopped")))}</div>`).document;
  const dot=stopped.querySelector(".sb-alert");
  assert.ok(dot);
  assert.equal(dot.getAttribute("aria-label"),"Gmail stopped: needs attention");
  assert.equal(dot.closest("a").getAttribute("href"),"/app/applications/inbox");
  assert.equal(stopped.querySelectorAll(".sb-alert").length,1);
  const failing=parseHTML(`<div>${renderToStaticMarkup(sidebar(health("failing")))}</div>`).document;
  assert.match(failing.querySelector(".sb-alert").className,/warn/);
  for(const quiet of [health("ok"),health("manual"),health("not_connected"),null]){
    assert.equal(parseHTML(`<div>${renderToStaticMarkup(sidebar(quiet))}</div>`).document.querySelectorAll(".sb-alert").length,0);
  }
});

test("the sidebar follows Gmail while the page stays open",async()=>{
  read=async route=>{assert.equal(route,"/api/inbox/health");return health("stopped");};
  const realInterval=globalThis.setInterval;let tick;
  globalThis.setInterval=(fn,ms)=>{assert.equal(ms,120000);tick=fn;return 0;};
  try{
    await mounted(sidebar(health("ok")),async container=>{
      assert.equal(container.querySelectorAll(".sb-alert").length,0);
      await act(async()=>{tick();await Promise.resolve();});
      assert.equal(container.querySelectorAll(".sb-alert").length,1);
    });
  }finally{globalThis.setInterval=realInterval;}
});

const capacity={keeping_up:true};
const sources=gmail=>parseHTML(`<div>${renderToStaticMarkup(React.createElement(SourcesTab,{report:null,hosts:null,capacity,schedule:null,gmail,tz:TZ,offset:0}))}</div>`).document;

test("Coverage, Sources says whether the scheduler and Gmail are running",()=>{
  const doc=sources(health("stopped",{reason:PERMISSION}));
  const rows=[...doc.querySelectorAll(".cov-running-row")];
  assert.equal(rows.length,2);
  assert.match(rows[0].textContent,/Scheduler.*Keeping up/);
  assert.match(rows[1].className,/cov-running-stop/);
  assert.match(rows[1].textContent,/Gmail.*Stopped after .*Google ended ACE's permission to read your email\./);
  assert.equal(rows[1].querySelector("a").getAttribute("href"),"/app/applications/inbox");
  assert.equal(rows[1].querySelector("a").textContent,"Reconnect in Inbox");
  const healthy=sources(health("ok",{last_good_check_at:new Date(Date.now()-120000).toISOString()}));
  const row=healthy.querySelectorAll(".cov-running-row")[1];
  assert.match(row.textContent,/Checked 2 minutes ago/);
  assert.equal(row.querySelector("a"),null);
  assert.equal(healthy.querySelectorAll(".cov-running-dot").length,0);
});
