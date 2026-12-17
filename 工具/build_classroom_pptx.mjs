#!/usr/bin/env node
// Classroom 的 PPTX 端：与 Beamer 共用角色原图、配色和 160 × 90 mm 版式。
import fs from 'node:fs/promises';
import { constants } from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { pathToFileURL } from 'node:url';

const [inputPath, outputPath] = process.argv.slice(2);
if (!inputPath || !outputPath) throw new Error('用法：node 工具/build_classroom_pptx.mjs input.json outputdir');
const input = JSON.parse(await fs.readFile(inputPath, 'utf8'));
if (input.deck?.schema !== 'classroom-slides/v1' || !Array.isArray(input.deck.slides) || !input.deck.slides.length) {
  throw new Error('输入必须包含非空 classroom-slides/v1 课件');
}
const runtime = path.join(os.homedir(), '.cache/codex-runtimes/codex-primary-runtime/dependencies');
process.env.RUNTIME_NODE_MODULES ||= path.join(runtime, 'node/node_modules');
const artifactPath = process.env.ARTIFACT_TOOL_PATH || path.join(runtime, 'node/node_modules/@oai/artifact-tool/dist/artifact_tool.mjs');
const { Presentation, PresentationFile, FileBlob } = await import(pathToFileURL(artifactPath).href);
let skillDir = process.env.SKILL_DIR;
if (!skillDir) {
  const parent = path.join(os.homedir(), '.codex/plugins/cache/openai-primary-runtime/presentations');
  const versions = (await fs.readdir(parent)).sort().reverse();
  for (const version of versions) {
    const candidate = path.join(parent, version, 'skills/presentations');
    if (await fs.stat(path.join(candidate, 'container_tools/artifact_tool_utils.mjs')).catch(() => false)) {
      skillDir = candidate; break;
    }
  }
}
if (!skillDir) throw new Error('找不到 presentations 技能验证器；请设置 SKILL_DIR');
const { finalizePresentation, resolvePresentationFont } = await import(pathToFileURL(path.join(skillDir, 'container_tools/artifact_tool_utils.mjs')).href);
const font = resolvePresentationFont({ fontFamily: process.env.CLASSROOM_PPTX_FONT || 'PingFang SC' });
const out = path.resolve(outputPath);
const staging = path.join(out, '.review');
const finalDir = path.join(out, '.final');
const review = path.resolve(process.env.CLASSROOM_PPTX_REVIEW_DIR || staging);
await fs.mkdir(staging, { recursive: true });
await fs.mkdir(finalDir, { recursive: true });
await fs.mkdir(review, { recursive: true });
const { theme, deck, roles = {} } = input;
const C = input.colors;
for (const name of ['Ink', 'Body', 'Blue', 'Red', 'Green', 'Line', 'Paper', 'Card', 'Sky', 'Pale', 'Muted', 'Decor']) {
  if (!/^#[0-9a-f]{6}$/i.test(C?.[name] || '')) throw new Error(`缺少有效主题颜色：${name}`);
}
const assets = new Map();
for (const item of input.assets || []) {
  assets.set(item.key, { ...item, bytes: await fs.readFile(item.path) });
}
const p = Presentation.create({ slideSize: { width: 1280, height: 720 } });
p.theme.colorScheme = { name: `${theme.name} Classroom`, themeColors: {
  accent1: C.Blue, accent2: C.Red, accent3: C.Green, accent4: C.Sky, accent5: C.Decor, accent6: C.Muted,
  bg1: C.Paper, bg2: C.Card, tx1: C.Ink, tx2: C.Body, dk1: C.Ink, dk2: C.Body,
  lt1: C.Card, lt2: C.Paper, hlink: C.Blue, folHlink: C.Red,
} };

function shape(owner, geometry, x, y, w, h, fill = 'none', stroke = 'none', width = 0, extra = {}) {
  return unique(owner, owner.shapes.add({ geometry, position: { left: x, top: y, width: w, height: h },
    fill, line: { fill: stroke, width }, ...extra }));
}
function unique(owner, element) {
  // artifact-tool 2.8.59 的布局/母版分配器重复返回 1，导出会吞掉同 ID 的元素。
  // ponytail: 仅补原生元素 ID；上游修复分配器后可移除此兼容。
  const children=[...owner.shapes.items,...owner.images.items];
  element.context._unregister(element.id);
  element.data.id=String(Math.max(0,...children.map(item=>Number(item.id)||0))+1);
  element.context._register(element);
  return element;
}
function text(owner, value, x, y, w, h, size = 31, color = C.Body, extra = {}) {
  const s = shape(owner, 'textbox', x, y, w, h);
  s.text = String(value || '');
  s.text.style = { typeface: font, fontSize: size, color, autoFit: 'none', wrap: 'square',
    insets: { top: 0, right: 0, bottom: 0, left: 0 }, ...extra };
  return s;
}
function line(owner, x1, y1, x2, y2, color = C.Line, width = 1.1) {
  // 原版边角折线保留为可编辑的 PPT 几何对象。
  const x = Math.min(x1, x2), y = Math.min(y1, y2);
  return unique(owner,owner.shapes.add({ geometry: 'custom', position: { left: x, top: y, width: Math.max(1, Math.abs(x2-x1)), height: Math.max(1, Math.abs(y2-y1)) },
    fill: 'none', line: { fill: color, width }, customPaths: [{ width: Math.max(1, Math.abs(x2-x1)), height: Math.max(1, Math.abs(y2-y1)),
      commands: [{ moveTo: { x: x1-x, y: y1-y } }, { lineTo: { x: x2-x, y: y2-y } }] }] }));
}
function image(owner, key, x, y, w, h) {
  const item = assets.get(key);
  if (!item) return;
  unique(owner,owner.images.add({ blob: item.bytes, contentType: 'image/png', alt: item.name || key,
    fit: 'contain', position: { left: x, top: y, width: w, height: h } }));
}
function roleImage(owner, role, x, y, w, h) { image(owner, roles[role] || role, x, y, w, h); }
function placeholder(owner, type, index, x, y, w, h, size, color, extra = {}) {
  const s = unique(owner,owner.placeholders.add({ type, index, geometry: 'textbox', text: '',
    position: { left: x, top: y, width: w, height: h }, fill: 'none', line: { fill: 'none', width: 0 } }));
  s.text.style = { typeface: font, fontSize: size, color, autoFit: 'none', wrap: 'square',
    insets: { top: 0, right: 0, bottom: 0, left: 0 }, ...extra };
  return s;
}
function border(owner, cover = false) {
  const y = cover ? 48 : 136, bottom = cover ? 656 : 648, h = bottom-y;
  shape(owner, 'roundRect', 40, y, 1200, h, C.Card, C.Line, 1.1,
    { borderRadius: ['eggy','doubao'].includes(theme.id) ? 32 : 12 });
  const L = (x1, y1, x2, y2, color = C.Decor, w = 2) => line(owner, x1, y1, x2, y2, color, w);
  const dot = (x, yy, r, color = C.Sky) => shape(owner, 'ellipse', x-r, yy-r, 2*r, 2*r, color);
  switch (theme.id) {
    case 'bright': L(64,y,368,y,C.Blue,3.7); break;
    case 'night': L(64,y,368,y,C.Sky,2.3); [1144,1176,1208].forEach(x=>dot(x,y+14,3)); break;
    case 'eggy':
      shape(owner,'roundRect',50,y+10,1180,h-20,'none',C.Decor,1,{borderRadius:24});
      [C.Red,C.Blue,C.Green].forEach((c,i)=>dot(1112+i*40,y+14,8,c)); break;
    case 'honor':
      for (const [x,d] of [[40,1],[1240,-1]]) for(const yy of [y,bottom]) {
        L(x,yy,x+d*64,yy,C.Decor,3.4); L(x,yy,x,yy+(yy===y?48:-48),C.Decor,3.4);
      }
      L(1128,y+13,1160,y+27); L(1160,y+27,1192,y+13); break;
    case 'genshin':
      shape(owner,'rect',52,y+12,1176,h-24,'none',C.Decor,.7);
      for(const x of [64,1216]) shape(owner,'diamond',x-12,y+8,24,32,'none',C.Decor,1.8);
      break;
    case 'peaceelite':
      L(40,y+40,40,y,C.Decor,4); L(40,y,144,y,C.Decor,4);
      L(1136,bottom,1240,bottom,C.Decor,4); L(1240,bottom,1240,bottom-40,C.Decor,4);
      for(let yy=y+64;yy<bottom-20;yy+=32)L(48,yy,58,yy,C.Line,1);
      for(let x=1112;x<=1208;x+=24)shape(owner,'rect',x,y+12,14,4,C.Decor); break;
    case 'identityv':
      L(64,y+12,64,bottom-12,C.Decor,1);
      for(let yy=y+32;yy<bottom-20;yy+=80)shape(owner,'arc',43,yy,19,11,'none',C.Decor,2);
      L(1176,y+8,1200,y+32);L(1200,y+32,1224,y+8);break;
    case 'naruto':
      for(const x of [38,1221])shape(owner,'roundRect',x,y-5,21,h+10,C.Pale,C.Decor,1.7,{borderRadius:6});
      L(64,y,336,y,C.Decor,2.8);shape(owner,'ellipse',1157,y+9,22,22,'none',C.Decor,1.7);
      L(1168,y+20,1200,y+20);L(1200,y+20,1184,y+5);break;
    case 'ultraman':
      shape(owner,'rect',48,y+8,1184,h-16,'none',C.Line,.7);
      L(1112,y,1160,y+18,C.Red,4.5);L(1160,y+18,1208,y,C.Red,4.5);
      shape(owner,'ellipse',1154,y+9,13,18,C.Sky,C.Card,1.4);
      L(48,y,376,y,C.Blue,3.7);for(let yy=bottom-96;yy<=bottom-48;yy+=24)L(1216,yy,1228,yy,C.Sky,1.1);break;
    case 'balala':
      L(56,y+16,56,bottom-16,C.Decor,3.4);L(64,y+16,64,bottom-16,C.Decor,.8);
      shape(owner,'star5',1125,y+8,24,24,C.Pale,C.Decor,1,{position:{left:1125,top:y+8,width:24,height:24,rotation:15}});
      shape(owner,'star5',1185,y+12,16,16,C.Pale,C.Decor,1);L(1104,y+8,1216,y+8,C.Decor,1);break;
    case 'doubao':
      shape(owner,'triangle',1152,bottom-1,40,18,C.Card,C.Line,1,{position:{left:1152,top:bottom-1,width:40,height:18,rotation:180}});
      L(1154,bottom,1189,bottom,C.Card,3);[1120,1152,1184].forEach(x=>dot(x,y+16,5));break;
  }
}

const master = p.masters.add(`${theme.name} · Classroom`);
master.background.fill = C.Paper;
roleImage(master,'wallpaper',0,0,1280,720);
shape(master,'rect',0,0,1280,720,`${C.Paper}/80`);
line(master,72,673,1208,673,C.Line,.9);
text(master,deck.course || '',80,683,1000,24,17,C.Muted);
roleImage(master,'mascot',625,677,30,29);
const layouts = new Map();
const kinds = {cover:'封面',intro:'导入',definition:'定义',theorem:'定理',method:'方法',example:'例题',answer:'解答',exercise:'练习',pitfall:'辨析',summary:'小结',homework:'作业',assets:'角色素材'};
// 每种教学页型都是实际可复用的 PowerPoint 布局，继承同一个母版。
for(const [kind,label] of Object.entries(kinds)) {
  const layout = p.layouts.add(`${label} · ${theme.name}`);
  layout.setParentLayoutId(master.id);border(layout,kind==='cover');
  if(kind==='cover') {
    text(layout,`${theme.name} · 数学课堂`,200,133,880,42,26,C.Red,{alignment:'center',bold:true});
    placeholder(layout,'title',0,120,220,1040,105,70,C.Ink,{alignment:'center',bold:true});
    placeholder(layout,'subtitle',1,160,330,960,68,31,C.Muted,{alignment:'center'});
    roleImage(layout,'banner',400,400,480,224);
  } else {
    const accent=['example','pitfall'].includes(kind)?C.Red:kind==='exercise'?C.Green:C.Blue;
    shape(layout,'roundRect',72,48,128,40,C.Pale,accent,1.1,{borderRadius:10});
    text(layout,label,82,52,108,33,23,accent,{bold:true,alignment:'center'});
    placeholder(layout,'title',0,224,40,960,66,48,C.Ink,{bold:true});
    line(layout,72,106,1208,106);
    placeholder(layout,'body',1,80,176,984,430,31,C.Body);
  }
  layouts.set(kind,layout);
}

const contentReport = [];
for(const [index,data] of deck.slides.entries()) {
  if(!layouts.has(data.kind))throw new Error(`未知页型：${data.kind}`);
  const layoutKind = data.kind === 'assets' && ![...assets.values()].some(a => a.kind === 'sticker') ? 'exercise' : data.kind;
  const slide=p.slides.add();slide.setLayout(layouts.get(layoutKind));
  slide.placeholders.getItem('title').text=data.title || (data.kind==='cover'?deck.title:'');
  text(slide,`${index+1} / ${deck.slides.length}`,1080,683,120,24,17,C.Muted,{alignment:'right'});
  if(data.kind==='cover') {
    slide.placeholders.getItem('subtitle').text=data.subtitle || deck.subtitle || '';
  } else if(data.kind==='assets') {
    const stickers=[...assets.values()].filter(a=>a.kind==='sticker');
    const columns=Math.min(5,stickers.length || 1), rows=Math.ceil(stickers.length/columns);
    const cellW=1090/columns,cellH=Math.min(220,430/Math.max(1,rows));
    for(const [i,a] of stickers.entries()) {
      const x=95+(i%columns)*cellW,y=172+Math.floor(i/columns)*cellH;
      image(slide,a.key,x+12,y,cellW-24,cellH-43);
      text(slide,a.name || a.key,x,y+cellH-40,cellW,33,22,C.Body,{alignment:'center'});
    }
  } else {
    let y=176;
    const body=data.body || [];
    const bodyHeight=body.reduce((h,s)=>h+Math.max(1,Math.ceil([...s].reduce((n,c)=>n+(/[\u0000-\u007f]/.test(c)?.5:1),0)/31))*46+10,0);
    const target=slide.placeholders.getItem('body');
    target.position={left:80,top:y,width:984,height:Math.max(1,bodyHeight)};
    target.text=body.join('\n');target.text.style={typeface:font,fontSize:31,color:C.Body,autoFit:'none',wrap:'square',lineSpacing:1.45,insets:{top:0,right:0,bottom:0,left:0}};
    y+=bodyHeight;
    if(data.formula?.text) {
      const lines = data.formula.text.split('\n').length;
      const height = lines * 60 + 28;
      shape(slide,'rect',80,y+6,984,height,C.Pale);
      text(slide,data.formula.text,102,y+17,940,lines*60,44,C.Ink,{alignment:'center'});y+=height+20;
    }
    for(const step of data.steps || []) {
      text(slide,step.label,80,y,155,45,27,C.Blue,{bold:true});
      const hh=Math.max(48,Math.ceil([...step.text].length/26)*44);
      text(slide,step.text,244,y,820,hh,31,C.Body);y+=hh+14;
    }
    if(data.options?.length) {
      const width=984/data.options.length;
      data.options.forEach((option,i)=>text(slide,`${String.fromCharCode(65+i)}. ${option}`,80+i*width,y+8,width-12,64,29,C.Body));
      y+=80;
    }
    if(data.note) {
      const height=Math.max(43,Math.ceil([...data.note].length/37)*38);
      text(slide,data.note,80,y+6,984,height,26,C.Blue);y+=height+12;
    }
    const writing=Math.max(0,Number(data.writing_mm || 0))*8;
    if(y+writing>626)throw new Error(`第${index+1}页正文与书写留白超出可用高度（${Math.round(y+writing)} > 626），请拆页`);
    contentReport.push({slide:index+1,bottom:y,writingPixels:writing});
    if(data.role)roleImage(slide,data.role,1082,448,136,176);
  }
  slide.speakerNotes.textFrame.setText(data.speaker_notes || `主题：${theme.name}。角色与背景沿用项目主题素材。${data.formula?.tex?`\n公式 LaTeX 源：${data.formula.tex}`:''}`);
}
const candidatePath=path.join(staging,'candidate.pptx');
await (await PresentationFile.exportPptx(p)).save(candidatePath);
await finalizePresentation({workspaceDir:out,candidatePath,finalPath:path.join(finalDir,'main.pptx'),
  pythonExecutable:process.env.RUNTIME_PYTHON || path.join(runtime,'python/bin/python3'),
  integrityValidatorPath:path.join(skillDir,'container_tools/inspect_presentation_package_integrity.py'),
  layoutValidatorPath:path.join(skillDir,'container_tools/inspect_presentation_layout_geometry.py'),
  layoutArgs:['--expected-slide-size-emu','12192000,6858000','--validate-bullet-geometry','--validate-heading-fit'],
  explicitTotalSlideCount:deck.slides.length,requiredNativeTableOwnerSlides:[],requiredNativeChartOwnerSlides:[],
  fontPolicy:{basis:'design',families:[font]},verifyArtifactToolImport:true,
  receiptPath:path.join(staging,'validation.json')});
await fs.copyFile(path.join(finalDir,'main.pptx'),path.join(out,'main.pptx'),constants.COPYFILE_EXCL);
await fs.unlink(path.join(finalDir,'main.pptx'));
await fs.rmdir(finalDir);
const exported=await PresentationFile.importPptx(await FileBlob.load(path.join(out,'main.pptx')));
for(const [index,slide] of exported.slides.items.entries()) {
  const name=`slide-${String(index+1).padStart(3,'0')}`;
  const preview=await exported.export({slide,format:'png',scale:1});
  const bytes=new Uint8Array(await preview.arrayBuffer());
  await fs.writeFile(path.join(review,`${name}.png`),bytes);
  if(index===0)await fs.writeFile(path.join(out,'preview.png'),bytes);
  const layout=await slide.export({format:'layout'});
  await fs.writeFile(path.join(review,`${name}.layout.json`),await layout.text());
}
if(review!==staging) {
  await fs.copyFile(path.join(staging,'validation.json'),path.join(review,'validation.json'));
  await fs.rm(staging,{recursive:true});
}
await fs.writeFile(path.join(review,'content-fit.json'),JSON.stringify(contentReport,null,2));
console.log(JSON.stringify({theme:theme.id,slides:deck.slides.length,font,pptx:path.join(out,'main.pptx'),review}));
