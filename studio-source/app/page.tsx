"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { animate, stagger } from "animejs";
import SubstepTrace from "./SubstepTrace";
import {annualDesign,isEpw,packWeather} from "./annualDesign";
import LdFlowDiagnostics,{type FlowData} from "./LdFlowDiagnostics";
import LdSchematic from "./LdSchematic";
import LdPerformance, {type PerformanceData} from "./LdPerformance";

type View = "intro" | "overview" | "wizard" | "autosizing" | "auto-results" | "calculating" | "result";
type AutoDesignCase = {city:string;ntu:number;installedModules:number|null;status:string;selectable:boolean;metrics?:{capacityDeficitHours:number;protectionHours:number;humidityUnmetHours:number};reason?:string;numericalWarning?:string};
type StudyCase={city:string;temperatureC:number;status:string;reason?:string;warnings?:string[];metrics?:Record<string,number|boolean|null>;monthly?:Array<Record<string,number>>};
const studyProfile="R012-dong30-fixed-flow-estimated-ntu-v1";
type HeatmapDay = {day:number;hours:number[]};
type HeatmapWeek = {week:number;hours:number[];days?:HeatmapDay[]};
type HeatmapMonth = {month:number;hours:number[];weeks?:HeatmapWeek[]};
type WeatherMonth = {month:number;outdoorTemp:number;outdoorHumidity:number;irradiation:number};
type ConcentrationHour = {hour:number;value:number};
type ConcentrationDay = {day:number;hours:ConcentrationHour[]};
type ConcentrationMonth = {month:number;days:ConcentrationDay[]};
type CalculationRegion = { ldFlowHourly?:FlowData; traceRequest?:Record<string,unknown>; key:string; label:string; best:Record<string,number|string|boolean>; monthly:Array<Record<string,number|string>>; weatherMonthly?:WeatherMonth[]; weatherHourly?:Array<{month:number;day:number;hour:number;outdoorTemp:number;outdoorHumidity:number;irradiance:number;duration:number}>; solutionConcentrationDrilldown?:ConcentrationMonth[]; unmetTrend?:Record<string,unknown>; ldUsageHeatmap?:HeatmapMonth[]; regUsageHeatmap?:HeatmapMonth[]; areaResults?:Array<Record<string,unknown>> };
type TemperatureCandidate = {regenTemp:number;tesSupplyTemp:number;status:string;collectorArea?:number;monthlyMinimumCoverage?:number;heatingKWh?:number;humidityUnmetHours?:number;reason?:string};
type TemperatureSelection = {mode:string;selectedRegenTemp:number;selectedTesSupplyTemp:number;candidates:TemperatureCandidate[];note?:string};
type CalculationSummary = { primaryKey:string; regions:(CalculationRegion&{temperatureSelection?:TemperatureSelection;ldPerformance?:PerformanceData;warnings?:string[];regeneratorModel?:Record<string,unknown>})[]; failedCount:number;failures?:Array<{key:string;label:string;reason:string}> };
type Design = {
  weatherMode: "standard" | "upload"; weatherDataset: string; weatherDatasets: string[]; analysisPeriod: "annual" | "custom"; simulationMonths: number[];
  uploadLatitude:number; uploadLongitude:number; uploadTimezone:number;
  buildingInputMode: "template" | "custom"; buildingUse: string; buildingSize: string; mallParking: "no" | "yes";
  buildingArea: number; parkingArea: number; parkingCollectorCoverage: number; operationHours: number; airflow: number;
  targetAbsHumidity: number; targetHumidityTolerance: number; solutionConcentration: number; lgRatio: number; absSolutionTemp:number; regenTemp: number|"";
  ldDesignMode:"auto"|"manual";
  regenTemperatureMode:"regional-auto"|"manual";
  regenLgRatio:number;
  dongNTU:number|""; regenInstalledModules:number|"";
  lgMode:"auto"|"fixed"; absTempMode:"auto"|"fixed"; regenMode:"auto"|"fixed";
  collectorType: string; targetSolarShare: number | ""; tesSupplyTemp: number; tesReturnTemp: number;
};

const initialDesign: Design = {
  weatherMode: "standard", weatherDataset: "seoul_epw", weatherDatasets: ["seoul_epw"], analysisPeriod:"annual", simulationMonths:Array.from({length:12},(_,index)=>index+1), uploadLatitude:37.5665, uploadLongitude:126.978, uploadTimezone:9, buildingInputMode: "template", buildingUse: "", buildingSize: "", mallParking: "no",
  buildingArea: 4982, parkingArea: 1800, parkingCollectorCoverage: 35, operationHours: 9, airflow: 7745,
  targetAbsHumidity: 10, targetHumidityTolerance: 0.5, solutionConcentration: 38, lgRatio: 1, absSolutionTemp:25, regenTemp: "",
  ldDesignMode:"auto", regenTemperatureMode:"regional-auto", lgMode:"auto", absTempMode:"auto", regenMode:"auto",
  regenLgRatio:1,
  dongNTU:"", regenInstalledModules:"",
  collectorType: "evacuated", targetSolarShare: "", tesSupplyTemp: 60, tesReturnTemp: 45,
};

const steps = [
  { no: "01", label: "WEATHER", title: "기상데이터를 선택하세요", copy: "표준 TMYx 지역 또는 보유 기상파일을 사용합니다." },
  { no: "02", label: "BUILDING", title: "건물 조건을 설정하세요", copy: "용도와 규모에 따라 최소 외기도입량을 산정합니다." },
  { no: "03", label: "LD DESIGN", title: "LD 산정 방식을 선택하세요", copy: "요구조건만 입력해 자동 산정하거나, 사용자 지정 운전조건을 적용합니다." },
  { no: "04", label: "SOLAR / TES", title: "태양열 설계 조건을 설정하세요", copy: "Dong 재생열 요구량과 태양열 공급을 연결해 목표 커버율에 필요한 집열기 면적을 산정합니다." },
];

const regionGeo:Record<string,{name:string;country:string;coordinates:[number,number];korea?:boolean}>= {
  seoul_epw:{name:"서울",country:"대한민국",coordinates:[126.978,37.5665],korea:true}, daejeon_tmyx:{name:"대전",country:"대한민국",coordinates:[127.3845,36.3504],korea:true},
  busan_tmyx:{name:"부산",country:"대한민국",coordinates:[129.0756,35.1796],korea:true}, gwangju_tmyx:{name:"광주",country:"대한민국",coordinates:[126.8526,35.1595],korea:true},
  daegu_tmyx:{name:"대구",country:"대한민국",coordinates:[128.6014,35.8714],korea:true}, incheon_tmyx:{name:"인천",country:"대한민국",coordinates:[126.7052,37.4563],korea:true},
  ulsan_tmyx:{name:"울산",country:"대한민국",coordinates:[129.3114,35.5384],korea:true},
  jeju_tmyx:{name:"제주",country:"대한민국",coordinates:[126.5312,33.4996],korea:true}, manila_tmy:{name:"마닐라",country:"필리핀",coordinates:[120.9842,14.5995]},
  hanoi_tmyx:{name:"하노이",country:"베트남",coordinates:[105.807,21.221]}, houston_tmyx:{name:"휴스턴",country:"미국",coordinates:[-95.36,29.98]},
  shanghai_tmyx:{name:"상하이",country:"중국",coordinates:[121.805,31.143]}, berlin_tmyx:{name:"베를린",country:"독일",coordinates:[13.317,52.458]},
};

export default function Home() {
  const [view, setView] = useState<View>("intro");
  const [step, setStep] = useState(0);
  const [design, setDesign] = useState<Design>(initialDesign);
  const [weatherFile, setWeatherFile] = useState<File | null>(null);
  const [resultSummary, setResultSummary] = useState<CalculationSummary | null>(null);
  const [calculationError, setCalculationError] = useState("");
  const [batchProgress,setBatchProgress]=useState<Array<{label:string;status:string;error:string}>>([]);
  const [autoCases,setAutoCases]=useState<AutoDesignCase[]>([]);
  const [studyCases,setStudyCases]=useState<StudyCase[]>([]);
  const [autoBase,setAutoBase]=useState<Design|null>(null);
  const screenRef = useRef<HTMLElement>(null);
  const progress = view === "intro" ? 0 : view === "wizard" ? step + 1 : 4;
  const ldRangeError = design.solutionConcentration<=36.4||design.solutionConcentration>39||design.lgRatio<1||design.lgRatio>3||design.absSolutionTemp<20||design.absSolutionTemp>31.4||(design.regenTemperatureMode==="manual"&&(design.regenTemp===""||!Number.isFinite(design.regenTemp)||design.regenTemp<50||design.regenTemp>70));
  const solarRangeError = design.targetSolarShare===""||!Number.isFinite(design.targetSolarShare)||design.targetSolarShare<1||design.targetSolarShare>100||!Number.isFinite(design.tesReturnTemp)||(design.regenTemperatureMode==="regional-auto"?design.tesReturnTemp>=65:!Number.isFinite(design.tesSupplyTemp)||design.tesSupplyTemp<=design.tesReturnTemp);

  const reset = useCallback(() => { setDesign(initialDesign); setWeatherFile(null); setResultSummary(null); setCalculationError(""); setStep(0); setView("intro"); }, []);
  const moveTo = useCallback((next: View) => {
    setView(next);
  }, []);

  useEffect(() => {
    if (view !== "intro") return;
    const start = (event: KeyboardEvent) => { if (!event.metaKey && !event.ctrlKey && !event.altKey) moveTo("overview"); };
    window.addEventListener("keydown", start, { once:true });
    return () => window.removeEventListener("keydown", start);
  }, [moveTo, view]);

  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    animate(".screen-reveal", { opacity:{from:0,to:1}, translateY:{from:16,to:0}, delay:stagger(55), duration:520, ease:"out(4)" });
    animate(".dial-ring-a", { rotate:360, duration:view === "calculating" || view === "autosizing" ? 1500 : 18000, loop:true, ease:"linear" });
    animate(".dial-ring-b", { rotate:-360, duration:view === "calculating" || view === "autosizing" ? 2300 : 24000, loop:true, ease:"linear" });
    animate(".pulse-dot", { scale:[{to:.4,duration:500},{to:1,duration:800}], opacity:[{to:.25,duration:500},{to:1,duration:800}], delay:stagger(70,{from:"center"}), loop:true, ease:"inOut(3)" });
  }, [step, view]);

  useEffect(() => {
    const receiveResult = (event:MessageEvent) => {
      if (event.origin !== window.location.origin) return;
      if (event.data?.type === "saldop:calculation-progress") {setBatchProgress(event.data.regions||[]);setCalculationError("");}
      if (event.data?.type === "saldop:calculation-complete") {
        if(event.data.summary?.failedCount){setCalculationError("모든 지역이 완료되지 않았습니다.");return;}
        setResultSummary(event.data.summary as CalculationSummary);
        setCalculationError("");
        setView("result");
      }
      if (event.data?.type === "saldop:calculation-failed") setCalculationError(event.data.message || "계산에 실패했습니다.");
    };
    window.addEventListener("message",receiveResult);
    return ()=>window.removeEventListener("message",receiveResult);
  },[]);

  const update = <K extends keyof Design>(key: K, value: Design[K]) => setDesign((current) => ({ ...current, [key]:value,
    ...(key==="regenTemp"&&typeof value==="number"&&Number.isFinite(value)?{tesSupplyTemp:value+5}:{}) }));
  const startCalculation = async () => {
    if (ldRangeError || solarRangeError) return;
    setResultSummary(null); setCalculationError(""); setStudyCases([]);setAutoBase(design);
    setView("autosizing");
    try {
      const uploaded=design.weatherMode==='upload';
      if(uploaded&&!weatherFile)throw new Error('기상파일을 선택하세요.');
      const packed=uploaded&&weatherFile?await packWeather(weatherFile,{latitude:design.uploadLatitude,longitude:design.uploadLongitude,timezone:design.uploadTimezone}):undefined;
      const targets=uploaded?[{key:'upload',label:weatherFile?.name||'개인 기상파일'}]:design.weatherDatasets.map(key=>({key,label:regionGeo[key].name}));
      const mark=(key:string,status:string,error='')=>setBatchProgress(current=>current.map((x,i)=>targets[i]?.key===key?{...x,status,error}:x));
      const automatic=design.regenTemperatureMode==='regional-auto';
      const stored=!uploaded&&design.buildingInputMode==='template'&&design.analysisPeriod==='annual';
      const regions:CalculationSummary['regions']=[];
      const failures:NonNullable<CalculationSummary['failures']>=[];
      setBatchProgress(targets.map(x=>({label:x.label,status:'대기',error:''})));
      for(const {key,label} of targets){
        try {
          const payload={...design,studyProfile,weatherDataset:key,analysisPeriodMode:design.analysisPeriod==='annual'?'annual':'custom',...(!automatic?{tesSupplyTemp:Number(design.regenTemp)+5}:{}),
            ...(design.buildingInputMode==='custom'?{mallParking:design.parkingArea>0?'yes':'no'}:{}),...(packed?{weatherFile:packed}:{})};
          let data;
          if(stored){
            // Standard weather and building: read the stored annual loads first.
            mark(key,automatic?'60·65·70°C 집열기 면적 비교 중':'집열기 면적 산정 중');
            const response=await fetch(automatic?'/api/temperature-design':'/api/simulate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
            const answer=await response.json();
            if(response.ok&&!answer.error)data=answer;
          }
          if(!data)data=await annualDesign(payload,automatic?[60,65,70]:[Number(design.regenTemp)],automatic,text=>mark(key,text));
          regions.push({...data,key,label,temperatureSelection:data.temperatureSelection||{mode:'manual',selectedRegenTemp:Number(design.regenTemp),selectedTesSupplyTemp:payload.tesSupplyTemp,candidates:[]}});
          mark(key,'완료');
        } catch(error) {
          const reason=error instanceof Error?error.message:'계산 응답 확인 실패';
          failures.push({key,label,reason});
          mark(key,'미산정',reason);
        }
      }
      if(!regions.length)throw new Error(failures.map(r=>`${r.label}: ${r.reason}`).join(' / '));
      setResultSummary({primaryKey:regions[0].key,regions,failedCount:failures.length,failures});setView('result');
    }catch(error){setCalculationError(error instanceof Error?error.message:'자동 설계 확인 실패');setView('auto-results');}
  };
  const appUrl = useMemo(() => {
    const params = new URLSearchParams({ ...Object.fromEntries(Object.entries(design).filter(([k,v])=>!["weatherDatasets","simulationMonths"].includes(k)&&v!=="").map(([k,v]) => [k,String(v)])), autorun:design.weatherMode === "standard" ? "1" : "0" });
    if(design.ldDesignMode==="auto"){params.set("regenLgRatio","1.2");}
    params.set("regenSizingMode","annual-auto");
    design.weatherDatasets.forEach((dataset)=>params.append("weatherDataset",dataset));
    design.simulationMonths.forEach((month)=>params.append("simulationMonth",String(month)));
    const origin=typeof window!=="undefined"?window.location.origin:"https://saldop.vercel.app";
    return `${origin}/engine/?${params.toString()}`;
  }, [design]);

  if (view === "result" && resultSummary) return <ResultOverview summary={resultSummary} design={design} onReset={reset} onCompare={()=>{setStep(3);setView('wizard');}} />;

  if(view==='autosizing')return <main className="entry wizard-screen is-calculating" ref={screenRef} aria-busy="true">
    <Logo reset={reset} progress={4}/>
    <section className="wizard-layout">
      <div className="calculating-copy screen-reveal"><p className="kicker">CALCULATION ENGINE</p><h1>설계 조합을<br/><em>계산하고 있습니다.</em></h1><p>시간별 기상조건과 LD 운전범위, 집열기 면적 후보를 순차적으로 평가합니다.</p></div>
      <ProgressDial progress={4} mode="calculating"/>
    </section>
    <section className="batch-progress" aria-live="polite"><b>모든 지역 계산 완료 후 결과를 표시합니다.</b><p>개인 기상파일이나 직접 입력한 조건은 1년을 새로 해석하므로 1~2분 정도 걸릴 수 있습니다. 이 화면을 닫지 마세요.</p>{batchProgress.map(r=><p key={r.label}>{r.label} · {r.status}</p>)}</section>
    <nav className="step-rail">{steps.map(item=><button key={item.no} className="done" disabled><span>{item.no}</span>{item.label}</button>)}</nav>
  </main>;

  if(view==='auto-results')return <main className="entry auto-design-screen">
    <Logo reset={reset} progress={4}/>
    <section><p className="kicker">SOLAR COLLECTOR SIZING</p><h1>태양열 집열기 면적 산정</h1>
      <p>Dong 연간 재생열 → 시간별 집열량 → 이상적 월간 TES → 목표 커버율 {design.targetSolarShare}%의 최소 집열기 면적</p>
      {calculationError&&<p role="alert">{calculationError}</p>}
      <ul aria-live="polite">{batchProgress.map(x=><li key={x.label}>{x.label} · {x.status}</li>)}</ul>
      <p>입력한 조건의 연간 해석이 끝나지 않으면 다른 조건의 결과를 대신 표시하지 않습니다.</p>
      <button onClick={()=>{if(autoBase)setDesign(autoBase);setCalculationError('');setStep(3);setView('wizard');}}>입력 조건으로 돌아가기</button>
    </section>
  </main>;

  if (view === "intro") return (
    <main className="entry intro-screen" ref={screenRef} onClick={() => moveTo("overview")}>
      <Logo reset={reset} />
      <section className="anime-hero screen-reveal">
        <div className="intro-copy">
          <p className="kicker">SOLAR ASSISTED LIQUID DESICCANT DESIGN PROGRAM</p>
          <h1 className="acronym-title">
            <span><em>S</em>olar-<em>A</em>ssisted</span>
            <span><em>L</em>iquid <em>D</em>esiccant</span>
            <span><em>D</em>esign <em>P</em>rogram.</span>
          </h1>
          <p className="lede">SALDDP는 태양열을 활용한 액체식 제습 시스템의 초기 설계를 돕습니다. 지역과 건물 조건에 따라 필요한 집열기 면적을 산정하고, 월별 재생열 수요와 태양열 공급량을 비교할 수 있습니다.</p>
        </div>
        <ProgressDial progress={0} mode="intro" />
      </section>
      <footer className="intro-footer contact-footer screen-reveal">
        <div className="contact-label"><span>CONTACT</span><small>PROJECT INQUIRY</small></div>
        <div className="contact-links">
          <a href="mailto:20231871@edu.hanbat.ac.kr" onClick={(event)=>event.stopPropagation()}>20231871@edu.hanbat.ac.kr ↗</a>
        </div>
        <small>CLICK OR PRESS ANY KEY TO START</small>
      </footer>
    </main>
  );

  if(view==="overview")return <SystemOverview onBack={()=>moveTo("intro")} onNext={()=>moveTo("wizard")} reset={reset}/>;

  const current = steps[step];
  return (
    <main className={`entry wizard-screen${view === "calculating" ? " is-calculating" : ""}`} ref={screenRef}>
      <Logo reset={reset} progress={progress} />
      <section className="wizard-layout">
        {view === "calculating" ? (
          <div className="calculating-copy screen-reveal"><p className="kicker">CALCULATION ENGINE</p><h1>설계 조합을<br /><em>계산하고 있습니다.</em></h1><p>시간별 기상조건과 LD 운전범위, 집열기 면적 후보를 순차적으로 평가합니다.</p></div>
        ) : (
          <div className="step-panel screen-reveal">
            <p className="kicker">STEP {current.no} · {current.label}</p><h1>{current.title}</h1><p className="step-copy">{current.copy}</p>
            <StepFields step={step} design={design} update={update} weatherFile={weatherFile} onWeatherFile={setWeatherFile} />
            {step===2&&<section className="ld-requirements auto-design-note"><h3>재생부 설치 대수 · 내부 자동 산정</h3><p>설치 대수를 직접 입력하지 않습니다. 고정 유량 모듈의 가동 대수·시간 비율로 재생량을 조절합니다. 농도 회복 설정은 1시간입니다.</p><small>60·65·70°C의 지역·규모 조합을 순차 계산합니다. 계산이 끝나지 않은 조건은 대기로 표시합니다.</small></section>}
            <div className="step-actions"><span>{step+1} / 4</span>{step===3?<span className="final-hint">오른쪽 원에서 계산 시작</span>:<span />}</div>
          </div>
        )}
        <ProgressDial progress={progress} mode={view === "calculating" ? "calculating" : step === 3 ? "ready" : "wizard"} onCalculate={startCalculation} calculateEnabled={!ldRangeError&&!solarRangeError} onNext={view === "wizard" && step < 3 && !(step===0&&design.weatherMode==="upload"&&!weatherFile) && (step!==1 || design.buildingInputMode!=="template" || Boolean(design.buildingUse&&design.buildingSize)) && !(step===2&&ldRangeError) ? ()=>setStep(step+1) : undefined} onPrev={view === "wizard" && step > 0 ? ()=>setStep(step-1) : undefined} buildingUse={design.buildingUse} buildingSize={design.buildingSize} ldError={step===2&&ldRangeError} />
      </section>
      {view==="calculating"&&<><iframe className="calculation-frame" title="SALDDP 계산 엔진" src={appUrl} onLoad={(event)=>{if(design.weatherMode==="upload"&&weatherFile)event.currentTarget.contentWindow?.postMessage({type:"saldop:weather-file",file:weatherFile},window.location.origin);}}/><section className="batch-progress" aria-live="polite"><b>모든 지역 계산 완료 후 결과를 표시합니다.</b>{batchProgress.map((r,i)=><p key={i}>{r.label} · {r.status}{r.error&&<small> — {r.error}</small>}</p>)}{calculationError&&<><p role="alert">{calculationError}</p><button onClick={()=>{setCalculationError("");(document.querySelector(".calculation-frame") as HTMLIFrameElement)?.contentWindow?.postMessage({type:"saldop:retry-failed"},window.location.origin)}}>실패 지역만 재시도</button></>}</section></>}
      <nav className="step-rail">{steps.map((item,index)=><button key={item.no} className={index===step&&view==="wizard"?"active":index<progress?"done":""} onClick={()=>{if(view==="wizard")setStep(index)}}><span>{item.no}</span>{item.label}</button>)}</nav>
    </main>
  );
}

function Logo({ reset, progress=0 }:{ reset:()=>void; progress?:number }) { return <header className="intro-nav screen-reveal"><button className="logo-button" onClick={(event)=>{event.stopPropagation();reset();}}>SALDDP<span>°</span></button><p>Solar + LD<br />Design program</p><div><span>{String(progress).padStart(2,"0")}</span><i style={{"--progress":`${progress*25}%`} as React.CSSProperties}/><span>04</span></div></header>; }

function StudyResult({result:c}:{result:StudyCase}) {
  const status:Record<string,string>={complete:"연속 1년 계산 완료",pending:"계산 대기",running:"계산 중",failed:"계산 오류 · 재검토 필요","needs-calculation":"별도 연간 계산 필요",infeasible:"재생 구동력 · 조건 재검토 필요","review-required":"연간 판정 미충족 · 검토 필요"};
  const m=c.metrics;
  const number=(v:unknown,digits=1)=>typeof v==='number'&&Number.isFinite(v)?v.toLocaleString('ko-KR',{maximumFractionDigits:digits}):'—';
  return <article className="study-result"><h2>{regionGeo[c.city]?.name||c.city} · {c.temperatureC}°C</h2>
    <p className="study-status">{status[c.status]||"게시 상태 확인 필요"}</p>{c.reason&&<p>{c.reason}</p>}
    {c.status==='complete'&&m&&<><div className="study-metrics">
      <p><b>농도 유지</b>{m.concentrationMaintained?'목표 38% 유지':'목표 미충족'}</p>
      <p><b>급기 습도 미충족</b>{number(m.humidityUnmetHours,3)} h</p>
      <p><b>연간 재생 가열량</b>{number(Number(m.heatingKWh)/1000)} MWh</p>
      <p><b>연간 제습 냉각량</b>{number(Number(m.coolingKWh)/1000)} MWh</p>
      <p><b>제습 유효도</b>{m.ABSEffectiveness===null?'가동 자료 없음':number(Number(m.ABSEffectiveness)*100,2)+' %'}</p>
      <p><b>재생 유효도</b>{m.REGEffectiveness===null?'가동 자료 없음':number(Number(m.REGEffectiveness)*100,2)+' %'}</p>
    </div><p>유효도는 가동 중 유효 구동력에 대한 실제 전달량의 적산 비율입니다. 정지시간을 0%로 넣은 단순 평균이 아닙니다.</p>
    <p>탱크 농도 {number(Number(m.concentrationMin)*100,4)}–{number(Number(m.concentrationMax)*100,4)} wt% · 온도 {number(m.tankMinC)}–{number(m.tankMaxC)}°C<br/>재생 용량 부족 {number(m.capacityDeficitHours,6)} h · 농도 보호 정지 {number(m.concentrationProtectionHours,6)} h</p>
    {Number(m.humidityUnmetHours)>0&&<p role="note">농도가 유지되어도 급기 습도 미충족이 남습니다. 전체 제습 목표를 달성한 설계로 해석하지 마세요.</p>}
    <details><summary>월별 결과</summary><div className="study-table" tabIndex={0} role="region" aria-label="월별 열량 및 습도 미충족 표"><table><thead><tr><th scope="col">월</th><th scope="col">가열 MWh</th><th scope="col">냉각 MWh</th><th scope="col">습도 미충족 h</th></tr></thead><tbody>{c.monthly?.map(r=><tr key={r.month}><th scope="row">{r.month}월</th><td>{number(r.heatingKWh/1000)}</td><td>{number(r.coolingKWh/1000)}</td><td>{number(r.humidityUnmetHours,3)}</td></tr>)}</tbody></table></div></details>
    <details><summary>내부 설계·유량 및 수치 검토</summary><p>설치 {number(m.installedModules,0)}대 · 최대 가동 {number(m.activeModulesPeak,0)}대<br/>최대 가동 중 전체 공기유량 {number(m.airOnPeakKgS,4)} kgDA/s<br/>최대 시간평균 공기유량 {number(m.airHourlyAveragePeakKgS,4)} kgDA/s<br/>연간 흡수 {number(m.absorbedKg)} kg · 재생 {number(m.regeneratedKg)} kg<br/>적분 시간간격 {number(m.actualStepS,4)} s</p><p>산정 대수는 추정 후보이며 최소 대수·설치 공간·팬·펌프·열원 타당성을 보장하지 않습니다.</p></details></>}
  </article>;
}

function SystemOverview({onBack,onNext,reset}:{onBack:()=>void;onNext:()=>void;reset:()=>void}) {
  const schematicDetails = [
    {no:"01",label:"외기·기상",title:"ASHRAE Climate Zone 대표지역",body:"ASHRAE Standard 169-2021의 열·습윤 기후구분을 기준으로 대표도시를 구성했습니다. 국내 주요 도시는 별도로 유지하고, 해외 비교군은 0A부터 5A까지 중복되지 않게 선택했습니다."},
    {no:"02",label:"건물",title:"건물 용도·최소 외기도입량",body:"오피스·판매시설·주거·병원·공장·농업시설의 표준 용도와 규모를 지원합니다. DOE Prototype의 연면적·재실밀도·스케줄을 건물 기준으로 사용하고, ASHRAE 62.1의 기본 구조 Vbz = Rp×Pz + Ra×Az에 따라 인원 기준 외기량과 면적 기준 외기량을 합산해 LD 외조기가 처리할 최소 외기도입량을 산정합니다."},
    {no:"03",label:"LD 외조기",title:"LD 제습·용액 재생",body:"제습부는 외기를 목표 급기 절대습도와 허용상한 이내로 처리합니다. 전체 외기량은 권장 장치 유량에 맞춰 병렬 분배하며, 제습 성능은 L/G와 제습부 입구 용액온도로 제어합니다. 재생부는 입력 용액온도와 모듈당 유량을 고정하고 가동 모듈 수·시간 비율을 조절하며 Dong 수치해석으로 재생열 요구량을 구합니다."},
    {no:"04",label:"집열기",title:"태양열 집열기 종류",body:"진공관형과 평판형 중 하나를 선택합니다. 각 형식의 효율곡선에 경사면 일사량·외기온도·작동온도를 적용해 시간별 유효 집열량을 계산하고, 목표 재생열 커버율을 만족하는 최소 면적을 탐색합니다."},
    {no:"05",label:"TES",title:"TES·보조열원",body:"초기 면적 산정에서는 월별로 이상적 무손실 TES를 가정합니다. 같은 달의 집열량을 재생열 수요에 배분하고, 부족분은 보조열원으로 공급합니다. 월간 이월은 없으며 실제 저장 용량과 충방전 성능은 별도 설계 대상입니다."}
  ];
  const [activeDetail,setActiveDetail] = useState<number|null>(null);
  const [portalReady,setPortalReady] = useState(false);
  const detail = activeDetail===null?null:schematicDetails[activeDetail];
  useEffect(()=>setPortalReady(true),[]);
  useEffect(()=>{
    if(activeDetail===null)return;
    const closeDetail=(event:KeyboardEvent)=>{if(event.key==="Escape")setActiveDetail(null)};
    window.addEventListener("keydown",closeDetail);
    return()=>window.removeEventListener("keydown",closeDetail);
  },[activeDetail]);
  return <main className="entry overview-screen"><Logo reset={reset}/><section className="system-overview screen-reveal"><header><div><span>SYSTEM DEFINITION</span><h2>SYSTEM SCHEMATIC</h2></div><small>INTRODUCTION · 00 / 04</small></header>
    <div className="system-scene" aria-label="SALDDP 시스템 구성도">
      <div className="scene-visual">
      <div className={`scene-canvas${activeDetail===0?" weather-detail-open":""}${activeDetail===1?" building-detail-open":""}${activeDetail===2?" ld-detail-open":""}${activeDetail===3?" collector-detail-open":""}`} onClickCapture={(event)=>{if((event.target as HTMLElement).closest(".ld-mini-close,.collector-mini-close"))window.setTimeout(()=>setActiveDetail(null),0)}}>
      <svg className="scene-art" viewBox="-120 0 1360 560" role="img" aria-label="외기, 건물, LD 외조기, 태양열 집열기와 축열조의 연결 구성">
        <defs>
          <linearGradient id="buildingFace" x1="0" x2="1"><stop stopColor="#343833"/><stop offset="1" stopColor="#20231f"/></linearGradient>
          <linearGradient id="roofFace" x1="0" y1="1"><stop stopColor="#343833"/><stop offset="1" stopColor="#4a4e47"/></linearGradient>
          <filter id="sceneGlow"><feGaussianBlur stdDeviation="5" result="blur"/><feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
          <marker id="airArrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0L8 4L0 8Z" fill="#ffd24c"/></marker>
          <marker id="coolArrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0L8 4L0 8Z" fill="#4ee7f0"/></marker>
          <marker id="intakeArrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0L8 4L0 8Z" fill="#a9ff41"/></marker>
          <marker id="heatArrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0L8 4L0 8Z" fill="#ff4f50"/></marker>
        </defs>
        <g className="scene-content" transform="translate(-40 0)">
        <g className="scene-sun" transform="translate(560 72)"><circle r="29"/><g>{Array.from({length:12}).map((_,i)=><line key={i} x1="0" y1="-42" x2="0" y2="-58" transform={`rotate(${i*30})`}/>)}</g></g>
        <g className="solar-beams" aria-hidden="true"><path d="M574 102C592 119 612 132 641 143"/><path d="M588 91C616 108 641 120 676 134"/><path d="M576 115C596 132 611 141 628 151"/></g>
        <g className="scene-cloud" transform="translate(126 210)"><path d="M0 30C0 8 20 1 37 12C47-15 92-8 94 22C123 18 134 58 104 65H20C-4 65-12 42 0 30Z"/></g>
        <g className="scene-ground"><path d="M210 450L625 286L1080 430L650 548Z"/><path d="M210 450L650 548L650 558L210 461Z"/></g>
        <g className="scene-building">
          <path className="building-left" d="M512 225L690 285V493L512 438Z"/>
          <path className="building-front" d="M690 285L909 213V420L690 493Z"/>
          <path className="building-roof" d="M512 225L730 158L909 213L690 285Z"/>
          {[0,1,2].map(row=>[0,1,2].map(col=><path key={`l${row}${col}`} className="scene-window" d={`M${540+col*48} ${274+row*54}l28 9v27l-28-9z`}/>))}
          {[0,1,2].map(row=>[0,1,2,3].map(col=><path key={`f${row}${col}`} className="scene-window" d={`M${720+col*43} ${304+row*48}l27-9v28l-27 9z`}/>))}
        </g>
        <g className="scene-collector" transform="translate(615 151)">{[0,1,2].map(i=><g key={i} transform={`translate(${i*70} ${i*5})`}><path d="M0 0L62-19L91-10L29 10Z"/><path d="M6-1L29 6M27-8L50-1M48-14L72-7"/></g>)}</g>
        <g className="scene-doas" transform="translate(327 320)"><path className="unit-top" d="M0 0L118-38L196-14L77 24Z"/><path className="unit-left" d="M0 0L77 24V112L0 88Z"/><path className="unit-front" d="M77 24L196-14V74L77 112Z"/><circle cx="117" cy="51" r="24"/><path d="M117 29V73M95 51H139"/></g>
        <g className="scene-tes" transform="translate(967 309)"><ellipse cx="44" cy="12" rx="43" ry="13"/><path d="M1 12V113C1 131 87 131 87 113V12"/><ellipse cx="44" cy="113" rx="43" ry="13"/><path className="tes-level" d="M8 61V111C8 123 80 123 80 111V61C60 70 28 70 8 61Z"/><text x="24" y="52">TES</text></g>
        <path className="flow-line flow-air" markerEnd="url(#airArrow)" d="M165 274C220 274 252 337 322 353"/>
        <path className="flow-line flow-supply" markerEnd="url(#coolArrow)" d="M465 350C520 398 560 396 606 341"/>
        <path className="flow-line flow-intake" markerEnd="url(#intakeArrow)" d="M594 257C559 207 493 219 477 306"/>
        <path className="flow-line flow-solar" markerEnd="url(#heatArrow)" d="M786 159C895 149 1012 196 1016 295"/>
        <path className="flow-line flow-heat" markerEnd="url(#heatArrow)" d="M968 360C820 349 648 267 472 333"/>
        <text className="flow-label" x="182" y="262">OUTDOOR AIR</text><text className="flow-label intake" x="492" y="218">OUTDOOR AIR INTAKE</text><text className="flow-label cool" x="500" y="445">DRY SUPPLY AIR</text><text className="flow-label heat" x="836" y="139">SOLAR HEAT</text>
        </g>
      </svg>
      {schematicDetails.map((item,index)=><button key={item.no} className={`scene-hotspot hotspot-${["weather","building","ld","solar","tes"][index]}${activeDetail===index?" selected":""}`} aria-label={`${item.no} ${item.label} 상세 보기`} aria-expanded={activeDetail===index} onClick={()=>setActiveDetail(activeDetail===index?null:index)}><b>{item.no}</b><em>{item.label}</em></button>)}
      {activeDetail===0&&<aside className="weather-mini-schematic" aria-label="ASHRAE Climate Zone 대표지역 설명"><button type="button" className="weather-mini-close" aria-label="기후대 설명 닫기" onClick={()=>setActiveDetail(null)}>×</button><header><span>ASHRAE STANDARD 169-2021</span><b>Climate Zone 대표지역</b><small>숫자는 열적 기후구분, A는 습윤(Humid) 조건을 뜻합니다. SALDDP는 제습·냉방 비교를 위해 습윤 기후대의 대표도시를 단계별로 구성합니다.</small></header><div className="climate-zone-grid"><article><b>0A</b><span>EXTREMELY HOT · HUMID</span><strong>마닐라</strong></article><article><b>1A</b><span>VERY HOT · HUMID</span><strong>하노이</strong></article><article><b>2A</b><span>HOT · HUMID</span><strong>휴스턴</strong></article><article><b>3A</b><span>WARM · HUMID</span><strong>상하이</strong></article><article><b>4A</b><span>MIXED · HUMID</span><strong>서울</strong></article><article><b>5A</b><span>COOL · HUMID</span><strong>베를린</strong></article></div><p className="weather-note"><b>국내 도시 제공 범위</b> 서울·대구·인천·광주·대전·울산은 4A, 부산·제주는 3A입니다. 화면의 기후대는 각 TMYx 파일에 포함된 ASHRAE 169-2021 메타데이터를 사용합니다.</p></aside>}
      {activeDetail===1&&<aside className="building-mini-schematic" aria-label="건물 모델과 최소 외기도입량 산정 근거"><button type="button" className="building-mini-close" aria-label="건물 상세 닫기" onClick={(event)=>{event.stopPropagation();setActiveDetail(null);}}>×</button><header><span>BUILDING MODEL &amp; OUTDOOR AIR BASIS</span><b>건물 모델·최소 외기도입량</b><small>건물 형상·재실조건과 용도별 외기 기준을 결합해 LD 외조기의 설계 처리풍량을 산정합니다.</small></header><div className="building-basis-flow"><article><em>DOE PROTOTYPE</em><h4>건물 조건</h4><p><b>A<sub>z</sub></b> 존 바닥면적</p><p><b>P<sub>z</sub></b> 설계 재실인원</p><p>용도별 재실·운전 스케줄</p></article><i>+</i><article><em>ASHRAE 62.1</em><h4>용도별 외기 기준</h4><p><b>R<sub>p</sub></b> 인원당 외기량</p><p><b>R<sub>a</sub></b> 면적당 외기량</p><p>공간 용도별 서로 다른 기준값</p></article><i>→</i><article className="building-result"><em>SALDDP · DOAS</em><h4>최소 외기도입량</h4><strong>V<sub>bz</sub> = R<sub>p</sub>P<sub>z</sub> + R<sub>a</sub>A<sub>z</sub></strong><p>전체 외기를 LD 병렬 모듈의 설계 처리풍량으로 사용</p></article></div><div className="building-use-list"><span>OFFICE</span><span>RETAIL</span><span>RESIDENTIAL</span><span>HOSPITAL</span><span>INDUSTRIAL</span><span>AGRICULTURE</span></div><p className="building-note"><b>현재 프로그램 산정 범위</b> 위 식은 존 호흡영역 외기량의 기본 구조입니다. 완전한 62.1 시스템 환기량 계산에서는 공기분배 유효도(E<sub>z</sub>)와 다중존 시스템 환기효율(E<sub>v</sub>)을 추가 검토해야 합니다.</p></aside>}
      {activeDetail===2&&<LdSchematic onClose={()=>setActiveDetail(null)}/>}
      {activeDetail===3&&<aside className="collector-mini-schematic" aria-label="태양열 집열기 종류 비교"><button type="button" className="collector-mini-close" aria-label="집열기 종류 비교 닫기" onClick={(event)=>{event.stopPropagation();setActiveDetail(0);}}>×</button><header><span>SOLAR THERMAL COLLECTOR TYPES</span><b>집열기 형식 비교</b><small>선택한 형식의 전용 성능식이 시간별 집열량과 필요 면적 계산에 적용됩니다.</small></header><div className="collector-type-grid"><article className="evacuated"><div className="collector-illustration" aria-hidden="true"><i/><i/><i/><i/><span/></div><div><em>EVACUATED TUBE</em><h4>진공관형 집열기</h4><p>이중 유리관 사이의 진공층이 대류·전도 열손실을 줄입니다. 외기와 작동유체의 온도차가 큰 조건에서도 상대적으로 유리합니다.</p><dl><div><dt>구조</dt><dd>독립 진공관 배열</dd></div><div><dt>성능식</dt><dd>η₀−a₁ΔT/G−a₂ΔT²/G</dd></div></dl></div></article><article className="flat"><div className="collector-illustration" aria-hidden="true"><span/><b>{Array.from({length:6}).map((_,i)=><i key={i}/>)}</b></div><div><em>FLAT PLATE</em><h4>평판형 집열기</h4><p>투명 덮개 아래 흡수판과 유로가 하나의 평판 모듈로 구성됩니다. 단순한 구조와 넓은 유효 흡수면이 특징입니다.</p><dl><div><dt>구조</dt><dd>흡수판·유로 일체형</dd></div><div><dt>성능식</dt><dd>Fᵣ[(τα)G−UₗΔT]</dd></div></dl></div></article></div><p className="collector-note">두 형식은 동일 식의 계수만 바꾸는 구조가 아닙니다. 진공관형은 2차 효율곡선, 평판형은 열제거계수·광학효율·열손실계수를 이용한 유효 집열식으로 각각 계산합니다.</p></aside>}
      <div className="scene-hint">설비 번호를 선택해 세부 계산 범위를 확인하세요</div>
      </div>
      </div>
      {detail&&activeDetail!==0&&activeDetail!==1&&activeDetail!==2&&activeDetail!==3&&<aside className="scene-detail-panel" role="dialog" aria-modal="true" aria-label={`${detail.label} 상세 설명`}><button type="button" className="scene-detail-close" aria-label="상세 설명 닫기" onClick={()=>setActiveDetail(null)}>×</button><b>{detail.no}</b><div><span>{detail.label}</span><h3>{detail.title}</h3><p>{detail.body}</p></div></aside>}
    </div>
    <div className="overview-grid"><article><span>USER INPUT</span><h3>사용자가 정하는 요구조건</h3><p>지역·건물·LD 조건과 재생 공급 용액 온도, 집열기 종류, 목표 재생열 커버율, TES 공급·환수 온도를 설정합니다. 표준 조건은 저장된 연간 해석 결과를 사용하고, 그 밖의 조건은 입력값으로 연간 해석을 새로 수행합니다.</p></article><article><span>PROGRAM OUTPUT</span><h3>프로그램 산정 결과</h3><p>목표 커버율에 필요한 집열기 면적, 월별 재생열 요구량·태양열 공급량·보조열량을 산정합니다. 농도·급기 습도·제습 및 재생 유효도도 함께 확인합니다.</p></article></div><div className="storyboard"><span>USE SCENARIO</span><ol><li><b>1</b><p>적용 지역과 표준 건물·규모를 선택합니다.</p></li><li><b>2</b><p>재생 공급 용액 온도를 입력합니다.</p></li><li><b>3</b><p>집열기·목표 커버율·TES 조건과 이상적 가정을 확인합니다.</p></li><li><b>4</b><p>산정된 집열기 면적과 월별 커버율·LD 성능을 비교합니다.</p></li></ol></div><p className="scope-note"><b>초기 산정 범위</b> Park 제습–Dong 재생–공통 수용액탱크에서 구한 재생열을 기존 태양열·이상적 월간 TES 계산에 연결합니다. 집열기 면적을 초기 추정하며 실제 TES 용량·열원 성능·경제성은 별도 검토가 필요합니다.</p><footer className="overview-actions"><button onClick={onBack}>← 인트로로</button><button onClick={onNext}>기상데이터 선택 시작 <i>→</i></button></footer></section>{portalReady&&activeDetail!==null&&activeDetail!==2&&createPortal(<button type="button" className="schematic-global-close" aria-label="스케메틱 상세 설명 닫기" onClick={()=>setActiveDetail(null)}>×</button>,document.body)}</main>;
}

function ProgressDial({progress,mode,onCalculate,calculateEnabled=true,onNext,onPrev,buildingUse,buildingSize,ldError=false}:{progress:number;mode:string;onCalculate?:()=>void;calculateEnabled?:boolean;onNext?:()=>void;onPrev?:()=>void;buildingUse?:string;buildingSize?:string;ldError?:boolean}) {
  const stageIcons = ["SALDDP", "☼", "▦", "◉", "☀"];
  const buildingIcons:Record<string,string> = {office:"🏢",mall:"🏬",residential:"🏠",hospital:"🏥",factory:"🏭",agriculture:"🌿"};
  const buildingLabels:Record<string,string> = {office:"OFFICE",mall:"RETAIL",residential:"RESIDENTIAL",hospital:"HOSPITAL",factory:"INDUSTRIAL",agriculture:"AGRICULTURE"};
  return <div className={`energy-dial dial-${mode} screen-reveal`} style={{"--filled":progress} as React.CSSProperties}>
    <div className="dial-glow"/><div className="dial-ring dial-ring-a"/><div className="dial-ring dial-ring-b"/><div className="dial-ticks"/>
    <div className="progress-arcs">{[0,1,2,3].map(index=><i key={index} className={index<progress?"filled":""}/>)}</div>
    {onPrev&&<button type="button" className="dial-sector-nav dial-sector-prev" onClick={onPrev} aria-label="이전 단계로 이동"><span><i>←</i> 이전 단계</span></button>}
    {onNext&&<button type="button" className="dial-sector-nav dial-sector-next" onClick={onNext} aria-label="다음 단계로 이동"><span>다음 단계 <i>→</i></span></button>}
    <div className="dial-core">{Array.from({length:20}).map((_,i)=><span className="pulse-dot" key={i}/>)}
      {mode === "ready" ? <button className="calculate-button" disabled={!calculateEnabled} onClick={onCalculate}><b>{calculateEnabled?"면적 산정":"조건 확인"}</b><small>{calculateEnabled?"CALCULATE COLLECTOR AREA":"CHECK INPUT & ASSUMPTIONS"}</small></button> : mode === "calculating" ? <div className="wait-status"><b>CALCULATING</b><small>지역별 계산 진행 중</small><em>모든 지역 완료까지 기다려 주세요</em></div> : ldError?<div className="dial-status stage-icon ld-error-icon"><b>!</b><small>RANGE ERROR</small></div>:<div className={`dial-status stage-icon stage-icon-${progress}${progress===2?` building-symbol size-${buildingSize||"none"}`:""}`}><b>{progress===2?(buildingIcons[buildingUse||""]||"?"):stageIcons[progress]}</b><small>{progress===2?(buildingLabels[buildingUse||""]||"SELECT BUILDING"):progress ? steps[progress-1].label : "START"}</small></div>}
    </div>
    <span className={`dial-label label-a${progress===1?" active":""}`}>WEATHER</span><span className={`dial-label label-building${progress===2?" active":""}`}>BUILDING</span><span className={`dial-label label-b${progress===3?" active":""}`}>LD CONTROL</span><span className={`dial-label label-c${progress===4?" active":""}`}>SOLAR / TES</span>
  </div>;
}

function StepFields({step,design,update,weatherFile,onWeatherFile}:{step:number;design:Design;update:<K extends keyof Design>(key:K,value:Design[K])=>void;weatherFile:File|null;onWeatherFile:(file:File|null)=>void}) {
  if(step===0) {
    const regions = [["seoul_epw","서울","4A"],["busan_tmyx","부산","3A"],["daegu_tmyx","대구","4A"],["incheon_tmyx","인천","4A"],["gwangju_tmyx","광주","4A"],["daejeon_tmyx","대전","4A"],["ulsan_tmyx","울산","4A"],["jeju_tmyx","제주","3A"],["manila_tmy","마닐라","0A"],["hanoi_tmyx","하노이","1A"],["houston_tmyx","휴스턴","2A"],["shanghai_tmyx","상하이","3A"],["berlin_tmyx","베를린","5A"]];
    const toggleRegion = (key:string) => {
      const selected = design.weatherDatasets.includes(key) ? design.weatherDatasets.filter(item=>item!==key) : [...design.weatherDatasets,key];
      if (!selected.length) return;
      update("weatherDatasets",selected);
      update("weatherDataset",selected[0]);
    };
    const toggleMonth=(month:number)=>{const selected=design.simulationMonths.includes(month)?design.simulationMonths.filter(item=>item!==month):[...design.simulationMonths,month].sort((a,b)=>a-b);if(selected.length)update("simulationMonths",selected)};
    return <div className="field-stack"><div className="choice-pills"><button className={design.weatherMode==="standard"?"selected":""} onClick={()=>update("weatherMode","standard")}>표준 기상데이터</button><button className={design.weatherMode==="upload"?"selected":""} onClick={()=>update("weatherMode","upload")}>개인 기상데이터</button></div>{design.weatherMode==="standard"?<fieldset className="region-selector"><legend>지역 선택 <span>{design.weatherDatasets.length}개 선택 · ASHRAE 169 Climate Zone</span></legend><div>{regions.map(([key,label,zone])=><label key={key} className={design.weatherDatasets.includes(key)?"selected":""}><input type="checkbox" checked={design.weatherDatasets.includes(key)} onChange={()=>toggleRegion(key)}/><i/><span>{label}<small>CZ {zone}</small></span></label>)}</div></fieldset>:<label className="weather-file-field">개인 기상파일<span className="weather-file-drop"><input type="file" accept=".xlsx,.xls,.csv,.txt,.epw" onChange={event=>onWeatherFile(event.target.files?.[0]||null)} /><b>{weatherFile?.name||"Excel, CSV 또는 EPW 파일 선택"}</b><i>UPLOAD ↗</i></span><small>지원 형식 · XLSX / XLS / CSV / TXT / EPW · 1년 시간별 자료. EPW가 아니면 기상청 ASOS 시간자료의 열(일시, 기온(°C), 습도(%), 일사(MJ/m2))이 필요합니다.</small></label>}{design.weatherMode==="upload"&&weatherFile&&!isEpw(weatherFile)&&<div className="field-grid"><NumberField label="관측지점 위도" unit="°" value={design.uploadLatitude} step={.01} min={-90} max={90} onChange={v=>update("uploadLatitude",v)}/><NumberField label="관측지점 경도" unit="°" value={design.uploadLongitude} step={.01} min={-180} max={180} onChange={v=>update("uploadLongitude",v)}/><NumberField label="표준시 (UTC+)" unit="h" value={design.uploadTimezone} step={.5} min={-12} max={14} onChange={v=>update("uploadTimezone",v)}/></div>}<div className="period-control"><label>분석 기간<select value={design.analysisPeriod} onChange={e=>{const mode=e.target.value as Design["analysisPeriod"];update("analysisPeriod",mode);if(mode==="annual")update("simulationMonths",Array.from({length:12},(_,index)=>index+1))}}><option value="annual">1년 전체</option><option value="custom">월별 다중선택</option></select></label>{design.analysisPeriod==="custom"&&<fieldset className="month-selector"><legend>계산할 월 <span>{design.simulationMonths.length}개월</span></legend><div>{Array.from({length:12},(_,index)=>index+1).map(month=><button type="button" key={month} className={design.simulationMonths.includes(month)?"selected":""} onClick={()=>toggleMonth(month)}>{month}월</button>)}</div></fieldset>}</div></div>;
  }
  if(step===1) {
    const defaults:Record<string,[number,number,number]> = {office_small:[511,795,9],office_medium:[4982,7745,9],office_large:[46320,72004,9],mall_small:[1147,4486,12],mall_medium:[2294,8973,12],mall_large:[5226,22220,12],residential_small:[1567,1517,24],residential_medium:[3135,3034,24],residential_large:[7837,7519,24],hospital_small:[4487,12702,24],hospital_medium:[11218,31755,24],hospital_large:[22436,63510,24],factory_small:[2418,2707,12],factory_medium:[4835,5414,12],factory_large:[9670,10828,24],agriculture_small:[300,2500,24],agriculture_medium:[1500,14500,24],agriculture_large:[6000,62000,24]};
    const applyTemplate = (use:string,size:string) => {const value=defaults[`${use}_${size}`];if(!value)return;update("buildingArea",value[0]);update("airflow",value[1]);update("operationHours",value[2]);};
    const setUse=(use:string)=>{update("buildingUse",use);applyTemplate(use,design.buildingSize)}; const setSize=(size:string)=>{update("buildingSize",size);applyTemplate(design.buildingUse,size)};
    const baseValueFields=<div className="field-grid"><NumberField label="연면적" unit="m²" value={design.buildingArea} step={10} onChange={v=>update("buildingArea",v)}/><NumberField label="처리풍량" unit="m³/h" value={design.airflow} step={10} onChange={v=>update("airflow",v)}/><label>운전 스케줄<select value={design.operationHours} onChange={e=>update("operationHours",Number(e.target.value))}><option value="9">09:00–18:00</option><option value="12">09:00–21:00</option><option value="24">24시간</option></select></label></div>;
    const parkingValueFields=<div className="field-grid parking-fields"><NumberField label="주차장·옥외공간 면적" unit="m²" value={design.parkingArea} step={10} onChange={v=>update("parkingArea",v)}/><NumberField label="집열기 설치 활용률" unit="%" value={design.parkingCollectorCoverage} step={1} onChange={v=>update("parkingCollectorCoverage",v)}/></div>;
    return <div className="field-stack"><label>건물 입력 방식<select value={design.buildingInputMode} onChange={e=>update("buildingInputMode",e.target.value as Design["buildingInputMode"])}><option value="template">표준 건물 모델</option><option value="custom">사용자 건물 정보 입력</option></select></label>{design.buildingInputMode==="template"&&<><div className="field-grid"><label>건물 용도<select value={design.buildingUse} onChange={e=>setUse(e.target.value)}><option value="" disabled>용도를 선택하세요</option><option value="office">오피스</option><option value="mall">쇼핑몰</option><option value="residential">주택</option><option value="hospital">병원</option><option value="factory">공장·산업시설</option><option value="agriculture">농업시설</option></select></label><label>규모<select value={design.buildingSize} onChange={e=>setSize(e.target.value)}><option value="" disabled>규모를 선택하세요</option><option value="small">소형</option><option value="medium">중형</option><option value="large">대형</option></select></label></div><label>주차장·옥외공간 집열기 활용<select value={design.mallParking} onChange={e=>update("mallParking",e.target.value as Design["mallParking"])}><option value="no">활용 안 함</option><option value="yes">활용함</option></select></label>{design.buildingUse&&design.buildingSize&&<div className="building-values">{baseValueFields}{design.mallParking==="yes"&&parkingValueFields}</div>}</>}{design.buildingInputMode==="custom"&&<div className="building-values">{baseValueFields}{parkingValueFields}</div>}</div>;
  }
  if(step===2) {
    const selectMode=(mode:Design["ldDesignMode"])=>{
      update("ldDesignMode",mode);
      if(mode==="auto"){update("lgMode","auto");update("absTempMode","auto");update("regenMode","fixed");update("regenLgRatio",1);}
    };
    return <div className="ld-fields">
      <section className="ld-requirements"><b>USER REQUIREMENTS</b><h3>목표 제습조건</h3>
        <div className="field-grid"><NumberField label="목표 급기 절대습도" unit="g/kgDA" value={design.targetAbsHumidity} step={.1} onChange={v=>update("targetAbsHumidity",v)}/><NumberField label="허용상한 여유" unit="g/kgDA" value={design.targetHumidityTolerance} step={.1} onChange={v=>update("targetHumidityTolerance",v)}/></div>
      </section>
      <section className="ld-requirements"><h3>재생 공급 용액 온도</h3>
        <label>재생 온도 선택 방식<select value={design.regenTemperatureMode} aria-describedby="regen-mode-help" onChange={e=>update('regenTemperatureMode',e.target.value as Design['regenTemperatureMode'])}><option value="regional-auto">지역별 자동 선택 · 최소 집열기 면적</option><option value="manual">직접 온도 설정</option></select></label>
        <p id="regen-mode-help">{design.regenTemperatureMode==='regional-auto'?'60·65·70°C와 TES 공급 65·70·75°C를 각각 비교합니다. 지역별로 목표 커버율을 만족하는 후보 중 집열기 면적이 가장 작은 온도를 선택합니다.':'입력한 재생 온도보다 TES 공급 온도를 5°C 높게 자동 설정합니다.'}</p>
        {design.regenTemperatureMode==='manual'&&<><label htmlFor="regen-study-temp">공급 용액 온도 (°C)</label><span className="number-wrap"><input id="regen-study-temp" type="number" min="50" max="70" step="any" required placeholder="50–70" value={design.regenTemp} aria-describedby="regen-study-help" aria-invalid={design.regenTemp!==""&&(design.regenTemp<50||design.regenTemp>70)} onChange={e=>update("regenTemp",e.target.value===""?"":Number(e.target.value))}/><i>°C</i></span><p id="regen-study-help">표준 조건의 60·65·70°C는 저장된 연간 해석 결과를 사용합니다. 그 외 온도는 보간하지 않고 연간 해석을 새로 수행합니다. 입력 온도는 연중 고정합니다.</p><div className="study-temperature-buttons">{[60,65,70].map(t=><button type="button" key={t} aria-pressed={design.regenTemp===t} onClick={()=>update("regenTemp",t)}>{t}°C</button>)}</div></>}
      </section>
      <div className="ld-design-mode">
        <button type="button" className={design.ldDesignMode==="auto"?"selected":""} onClick={()=>selectMode("auto")}><b>OPERATING CONTROL</b><strong>운전조건 자동 조정</strong><small>제습은 Park 실험식, 재생은 Dong 교차류 수치해석을 사용합니다.</small></button>
        <button type="button" className={design.ldDesignMode==="manual"?"selected":""} onClick={()=>selectMode("manual")}><b>USER DEFINED</b><strong>사용자 운전조건 적용</strong><small>지정한 조건을 고정하거나 선택 변수만 조정합니다.</small></button>
      </div>
      <div className="ld-auto-scope">
        <h4>제습부 · 유지한 Park 제어 조건</h4>
        <div className="ld-range-grid"><p><b>목표 탱크 LiCl</b>36.4 초과–39.0 wt%</p><p><b>제습 L/G</b>1.0–3.0</p><p><b>제습 용액온도</b>20.0–31.4 °C</p></div>
        <h4>재생부 · Dong 고정 유량 연구 조건</h4>
        <div className="ld-range-grid"><p><b>공기유량 / 모듈</b>0.05016375 kgDA/s</p><p><b>용액유량 / 모듈</b>0.05016375 kg/s</p><p><b>액기비 / 격자</b>1.0 / 30×30</p></div>
        <p>Dong 충전재 크기 0.7×0.35×0.35 m · 명목 유효 접촉면적 27.86875 m²/모듈. 공통 완전혼합 탱크와 이상적 가열·냉각을 가정합니다.</p>
        <p>추정 NTU 0.155187을 유지합니다. 모듈당 유량·입력 공급온도는 고정하고 가동 대수·가동 시간 비율을 조절합니다. 실측 성능이나 에너지 최적제어는 아닙니다.</p>
        <small>가동률은 시간 비율입니다. 순간 풍량이나 팬 속도가 아니며, 시간평균 유량에는 정지시간이 포함됩니다.</small>
      </div>
      {design.ldDesignMode==="manual"&&<>
        <div className="field-grid">
          <NumberField label="LiCl 초기 농도" unit="%" value={design.solutionConcentration} step={.1} min={36.5} max={39} onChange={v=>update("solutionConcentration",v)}/>
          <NumberField label="초기 L/G" unit="-" value={design.lgRatio} step={.1} min={1} max={3} onChange={v=>update("lgRatio",v)}/>
          <NumberField label="제습부 용액온도" unit="°C" value={design.absSolutionTemp} step={.1} min={20} max={31.4} onChange={v=>update("absSolutionTemp",v)}/>
        </div>
        <div className="ld-mode-grid">
          <label>L/G 제어<select value={design.lgMode} onChange={e=>update("lgMode",e.target.value as Design["lgMode"])}><option value="auto">자동조정</option><option value="fixed">입력값 고정</option></select></label>
          <label>제습부 온도 제어<select value={design.absTempMode} onChange={e=>update("absTempMode",e.target.value as Design["absTempMode"])}><option value="auto">자동조정</option><option value="fixed">입력값 고정</option></select></label>
        </div>
      </>}
    </div>;
  }
  return <section className="ld-requirements study-confirm"><h3>집열기 · 목표 커버율 · TES</h3>
    <div className="field-grid"><label>집열기 종류<select value={design.collectorType} onChange={e=>update('collectorType',e.target.value)}><option value="evacuated">진공관형</option><option value="flat">평판형</option></select></label>
      <label>목표 재생열 커버율<span className="number-wrap"><input aria-label="목표 재생열 커버율 (%)" type="number" min={1} max={100} step={1} placeholder="1–100" value={design.targetSolarShare} onChange={e=>update('targetSolarShare',e.target.value===''?'':Number(e.target.value))}/><span>%</span></span></label>
      <label>TES 공급 온도<span className="number-wrap"><input aria-describedby="tes-temperature-help" readOnly value={design.regenTemperatureMode==='regional-auto'?'지역별 65 · 70 · 75':design.regenTemp===''?'':Number(design.regenTemp)+5}/><span>°C</span></span></label>
      <NumberField label="TES 환수 온도" unit="°C" value={design.tesReturnTemp} step={1} onChange={v=>update('tesReturnTemp',v)}/>
    </div>
    <p id="tes-temperature-help">{design.regenTemperatureMode==='regional-auto'?'지역마다 재생 60·65·70°C / TES 65·70·75°C 조합을 비교합니다.':'재생 공급 용액 '+design.regenTemp+'°C / TES 공급 '+(Number(design.regenTemp)+5)+'°C를 적용합니다.'} 부하가 있는 모든 달의 커버율이 목표 이상이 되는 집열기 면적을 탐색합니다.</p>
    <p>TES는 같은 달 안에서 손실·용량·충방전 제한 없이 열을 이용하며 월간 이월은 없습니다. 실제 TES 크기와 시간별 열 자립을 확정하는 계산은 아닙니다. 집열기 작동온도는 공급·환수 온도의 평균값입니다.</p>
    {design.regenTemperatureMode==='regional-auto'&&design.tesReturnTemp>=65&&<p role="alert">세 온도를 모두 비교하려면 TES 환수 온도를 65°C 미만으로 입력하세요.</p>}
  </section>;
}

function ResultOverview({summary,design,onReset,onCompare}:{summary:CalculationSummary;design:Design;onReset:()=>void;onCompare?:()=>void}) {
  const [showOptions,setShowOptions]=useState(false);
  const [selectedDetail,setSelectedDetail]=useState<""|"dehum"|"unmet"|"area">("");
  const [heatmapRegionKey,setHeatmapRegionKey]=useState(summary.primaryKey);
  const [weatherRegionKey,setWeatherRegionKey]=useState(summary.primaryKey);
  const [summaryRegionKey,setSummaryRegionKey]=useState(summary.primaryKey);
  const [heatmapMode,setHeatmapMode]=useState<"abs"|"reg">("abs");
  const primary=summary.regions.find(item=>item.key===summaryRegionKey)||summary.regions[0];
  const temperature=primary.temperatureSelection;
  const heatmapRegion=summary.regions.find(item=>item.key===heatmapRegionKey)||primary;
  const weatherRegion=summary.regions.find(item=>item.key===weatherRegionKey)||primary;
  const n=(value:unknown)=>Number(value)||0; const best=primary.best;
  const coverage=n(best.monthlyMinimumCoverage)*100; const dehum=n(best.dehumidificationAchievement)*100;
  const monthly=primary.monthly||[]; const monthlyMax=Math.max(1,...monthly.flatMap(item=>[n(item.load),n(item.solar)]));
  const monthlyTicks=Array.from({length:5},(_,index)=>monthlyMax*(4-index)/4);
  const unmet=primary.unmetTrend||{}; const averageExcess=n(unmet.averageHumidityExcess); const heatmap=(heatmapMode==="abs"?heatmapRegion.ldUsageHeatmap:heatmapRegion.regUsageHeatmap)||[];
  const [selectedHeatmapMonth,setSelectedHeatmapMonth]=useState<number|null>(null);
  const heatmapRows=selectedHeatmapMonth===null?heatmap.map(row=>({label:`${row.month}월`,hours:row.hours,month:row.month})):((heatmap.find(row=>row.month===selectedHeatmapMonth)?.weeks)||[]).map(row=>({label:`${row.week}주차`,hours:row.hours,month:selectedHeatmapMonth}));
  const heatmapHours=heatmapMode==="reg"||design.operationHours===24?Array.from({length:24},(_,hour)=>hour):Array.from({length:Math.min(design.operationHours,15)},(_,index)=>9+index);
  const heatmapColumns=`42px repeat(${heatmapHours.length},minmax(15px,1fr))`;
  const parkingUsed=design.buildingInputMode==="custom"||design.mallParking==="yes";
  const installableArea=parkingUsed?Math.max(0,design.parkingArea)*Math.min(100,Math.max(0,design.parkingCollectorCoverage))/100:0;
  return <main className="result-screen">
    <header className="result-nav"><button onClick={onReset}>SALDDP<span>°</span></button>{onCompare&&<button onClick={onCompare}>태양열 조건 변경</button>}<div><strong>CALCULATION COMPLETE</strong><small>{summary.regions.length}개 지역 분석 완료{summary.failedCount?` · ${summary.failedCount}개 미산정`:""}</small></div></header>
    <section className="result-heading"><div><p>DESIGN OUTPUT · 연면적 {design.buildingArea.toLocaleString()} m² · {primary.label}</p><div className="result-title-row"><h1>설계 결과 <em>요약</em></h1>{summary.regions.length>1&&<label className="summary-region-select"><span>요약 지역</span><select value={summaryRegionKey} onChange={e=>{const key=e.target.value;setSummaryRegionKey(key);setWeatherRegionKey(key);setHeatmapRegionKey(key);setSelectedHeatmapMonth(null)}}>{summary.regions.map(region=><option key={region.key} value={region.key}>{region.label}</option>)}</select></label>}</div></div><p>핵심 성능과 월별 에너지 흐름을 요약했습니다. 아래 결과 항목을 선택하면 이 화면 안에서 상세 그래프와 시간별 데이터를 이어서 확인할 수 있습니다.</p></section>
    {summary.failures&&summary.failures.length>0&&<section className="ld-output-strip" role="status"><h2>결과를 제시하지 못한 지역</h2><ul>{summary.failures.map(row=><li key={row.key}><b>{row.label}</b> — {row.reason}</li>)}</ul></section>}
    {temperature&&<section className="ld-output-strip temperature-selection"><header><span>REGIONAL TEMPERATURE</span><h2>{primary.label} · {temperature.mode==='regional-min-area'?'최소 집열기 면적 기준 선택':'직접 온도 설정'}</h2></header>
      <p><b>재생 공급 용액 {temperature.selectedRegenTemp}°C · TES 공급 {temperature.selectedTesSupplyTemp}°C</b></p>
      {temperature.candidates.length>0&&<details><summary>60·65·70°C 후보 비교</summary><div className="study-table" role="region" aria-label={`${primary.label} 재생 온도별 집열기 면적 비교`} tabIndex={0}><table><thead><tr><th scope="col">재생 / TES</th><th scope="col">집열기 면적 (m²)</th><th scope="col">월 최저 커버율</th><th scope="col">급기 미충족 (h)</th><th scope="col">판정</th></tr></thead><tbody>{temperature.candidates.map(row=><tr key={row.regenTemp}><th scope="row">{row.regenTemp} / {row.tesSupplyTemp}°C</th><td>{row.collectorArea===undefined?'—':row.collectorArea.toLocaleString('ko-KR',{maximumFractionDigits:1})}</td><td>{row.monthlyMinimumCoverage===undefined?'—':(row.monthlyMinimumCoverage*100).toFixed(1)+'%'}</td><td>{row.humidityUnmetHours===undefined?'—':row.humidityUnmetHours}</td><td>{row.regenTemp===temperature.selectedRegenTemp?'선택':row.status==='eligible'?'비교 후보':row.reason||'커버율 미충족'}</td></tr>)}</tbody></table></div><p>동일 면적이면 낮은 온도를 선택합니다. 면적 산정 단위는 0.1 m²이며, 급기 습도 미충족과 실제 열교환기·TES 성능은 별도 확인 대상입니다.</p></details>}
    </section>}
    <section className="metric-grid">
      <article><span>REQUIRED AREA</span><b>{n(best.collectorArea).toLocaleString(undefined,{maximumFractionDigits:1})}</b><small>m² · 최소 집열기 면적</small></article>
      <article><span>COLLECTOR / BUILDING</span><b>{design.buildingArea>0?(n(best.collectorArea)/design.buildingArea*100).toFixed(1):"—"}</b><small>% · 입력 연면적 대비 집열기 면적<br/>{design.buildingArea.toLocaleString()} m² 기준 · 옥상 점유율 아님</small></article>
      <article><span>MIN. COVERAGE</span><b>{coverage.toFixed(1)}</b><small>% · 월별 최저 커버율</small></article>
      <article><span>DEHUMIDIFICATION</span><b>{dehum.toFixed(1)}</b><small>% · 기간 총제습량 / 목표량<br/>시간별 미충족은 별도 판정</small></article>
      <article><span>UNMET HOURS</span><b>{n(best.unmetHours).toLocaleString()}</b><small>h · 시간평균 급기의 허용상한 초과</small></article>
      <article><span>AVERAGE EXCESS</span><b>{averageExcess.toFixed(2)}</b><small>g/kgDA · 미충족 시간 평균 초과</small></article>
    </section>
    {installableArea>0&&<section className="ld-output-strip" aria-label="주차장·옥외공간 설치 가능 면적 비교">
      <header><span>INSTALLABLE AREA</span><h2>{primary.label} · 주차장·옥외공간 설치 가능 면적 비교</h2></header>
      <div>
        <article><small>설치 가능 면적</small><b>{installableArea.toLocaleString(undefined,{maximumFractionDigits:1})} m²</b><small>면적 {design.parkingArea.toLocaleString()} m² × 활용률 {design.parkingCollectorCoverage}%</small></article>
        <article><small>소요 집열면적</small><b>{n(best.collectorArea).toLocaleString(undefined,{maximumFractionDigits:1})} m²</b><small>목표 커버율을 만족하는 최소 면적</small></article>
        <article><small>설치 가능 면적 대비 비율</small><b>{(n(best.collectorArea)/installableArea*100).toFixed(1)}%</b><small>소요 집열면적 ÷ 설치 가능 면적</small></article>
        <article><small>{n(best.collectorArea)>installableArea?"추가로 확보할 면적":"남는 설치 가능 면적"}</small><b>{Math.abs(n(best.collectorArea)-installableArea).toLocaleString(undefined,{maximumFractionDigits:1})} m²</b><small>옥상 면적은 포함하지 않음</small></article>
      </div>
      <p>주차장·옥외공간만 비교한 값이며 집열면적의 산정 결과는 바꾸지 않습니다. 집열기의 설치 간격과 점검 통로는 별도로 검토하세요.</p>
    </section>}
    <section className="ld-output-strip">
      <header><span>DONG NUMERICAL · ESTIMATED SCENARIO</span><h2>설치 용량과 실제 가동 조건</h2></header>
      <p>추정 전달 입력을 사용한 계산입니다. 장치 실측 검증이나 확정 설계값이 아닙니다. 열 커버율 100%도 습도·농도 유지 성공을 보장하지 않습니다.</p>
      <div>
        <article><small>제습 / 재생 설치 대수</small><b>{n(best.absorberModules)} / {n(best.regeneratorModules)}대</b><small>재생 설치 대수는 연간 고정</small></article>
        <article><small>재생 가동 대수 최댓값</small><b>{n(primary.regeneratorModel?.activeModulesPeak)}대</b><small>순간 가동 대수 · 시간평균과 구분</small></article>
        <article><small>전체 공기유량 · 가동 중 최대</small><b>{n(primary.regeneratorModel?.airOnPeakKgS).toFixed(2)} kgDA/s</b><small>시간평균 최대 {n(primary.regeneratorModel?.airHourlyMeanPeakKgS).toFixed(2)} kgDA/s</small></article>
        <article><small>전체 용액유량 · 가동 중 최대</small><b>{n(primary.regeneratorModel?.solutionOnPeakKgS).toFixed(2)} kg/s</b><small>시간평균 최대 {n(primary.regeneratorModel?.solutionHourlyMeanPeakKgS).toFixed(2)} kg/s</small></article>
        <article><small>재생 용량 부족</small><b>{n(primary.regeneratorModel?.capacityDeficitHours).toFixed(2)} h</b><small>요구 재생률을 감당하지 못한 시간</small></article>
        <article><small>농도 보호에 의한 제습 정지</small><b>{n(primary.regeneratorModel?.protectionHours).toFixed(2)} h</b><small>농도 유지 성공과 별도 판정</small></article>
      </div>
      <p>모듈당 공기·용액 유량 각각 0.05016375 kg/s · 추정 NTU 0.155187 · 재생 L/G 1.0 · 공급 용액 {temperature?.selectedRegenTemp??design.regenTemp}°C 고정. 가동 대수와 가동 시간 비율을 조절합니다.</p>
      <details><summary>계산 가정과 경고 확인</summary><ul>{primary.warnings?.map((message,i)=><li key={i}>{message}</li>)}</ul></details>
    </section>
    <section className="result-dashboard">
      <GeographicAnalysis buildingArea={design.buildingArea} regions={summary.regions} selectedKey={primary.key} onSelect={key=>{setSummaryRegionKey(key);setWeatherRegionKey(key);setHeatmapRegionKey(key);setSelectedHeatmapMonth(null)}}/>
      <WeatherChart region={weatherRegion} regions={summary.regions} selectedKey={weatherRegionKey} onSelect={setWeatherRegionKey}/>
      <article className="chart-card monthly-card"><header><div><span>MONTHLY ENERGY FLOW</span><h2>재생열 요구량과 태양열 공급</h2><small>두 막대는 동일한 0점과 동일한 에너지 축을 사용합니다. 같은 값은 같은 높이로 표시됩니다.</small></div><div className="chart-legend"><i/>재생열 요구량 <i/>태양열 실사용</div></header><div className="bar-axis-layout"><div className="bar-y-title">에너지 (kWh)</div><div className="bar-y-ticks">{monthlyTicks.map(value=><span key={value}>{Math.round(value).toLocaleString()}</span>)}</div><div className="monthly-bars">{monthly.map((item,index)=><div className="month-group" key={index}><div><i data-value={n(item.load)>0?(n(item.load)>=1000?`${(n(item.load)/1000).toFixed(1)}k`:Math.round(n(item.load))):undefined} style={{height:`${n(item.load)/monthlyMax*100}%`}} title={`요구량 ${n(item.load).toFixed(0)} kWh`}/><i data-value={n(item.solar)>0?(n(item.solar)>=1000?`${(n(item.solar)/1000).toFixed(1)}k`:Math.round(n(item.solar))):undefined} style={{height:`${n(item.solar)/monthlyMax*100}%`}} title={`태양열 ${n(item.solar).toFixed(0)} kWh`}/></div><span>{String(item.month||index+1).replace("월","")}월</span></div>)}</div><div className="bar-x-title">월</div></div></article>
      <article className="chart-card balance-card"><header><div><span>ENERGY BALANCE</span><h2>선택기간 에너지 구성</h2></div></header><div className="balance-ring" style={{"--coverage":`${Math.min(100,n(best.solarUseCoverage)*100)}%`} as React.CSSProperties}><div><b>{(n(best.solarUseCoverage)*100).toFixed(1)}%</b><small>실사용 커버율</small></div></div><dl><div><dt>재생열 요구량</dt><dd>{n(best.regenNeed).toLocaleString()} kWh</dd></div><div><dt>태양열 실사용</dt><dd>{n(best.usefulSolar).toLocaleString()} kWh</dd></div><div><dt>보조열원</dt><dd>{n(best.auxEnergy).toLocaleString()} kWh</dd></div></dl></article>
      <article className={`chart-card heatmap-card ${heatmapMode==="reg"?"regeneration":"dehumidification"}`}><header><div><span>LD OPERATION HEATMAP</span><h2>{selectedHeatmapMonth===null?`월·시간대별 ${heatmapMode==="abs"?"제습":"재생"} 가동률`:`${selectedHeatmapMonth}월 주차·시간대별 ${heatmapMode==="abs"?"제습":"재생"} 가동률`}</h2><small>{selectedHeatmapMonth===null?(heatmapMode==="abs"?"설정한 제습 운전시간만 확대 표시합니다. 월을 누르면 주차별 상세를 확인할 수 있습니다.":"운전 종료 후 재생을 포함해 24시간을 표시합니다. 월을 누르면 주차별 상세를 확인할 수 있습니다."):"1주차 1~7일 · 2주차 8~14일 · 3주차 15~21일 · 4주차 22일~말일"}</small></div><div className="heatmap-tools"><div className="heatmap-mode"><button className={heatmapMode==="abs"?"selected":""} onClick={()=>{setHeatmapMode("abs");setSelectedHeatmapMonth(null)}}>제습 가동률</button><button className={heatmapMode==="reg"?"selected":""} onClick={()=>{setHeatmapMode("reg");setSelectedHeatmapMonth(null)}}>재생 가동률</button></div>{summary.regions.length>1&&<label>지역<select value={heatmapRegionKey} onChange={e=>{setHeatmapRegionKey(e.target.value);setSelectedHeatmapMonth(null)}}>{summary.regions.map(region=><option key={region.key} value={region.key}>{region.label.split(" · ")[0]}</option>)}</select></label>}{selectedHeatmapMonth!==null&&<button onClick={()=>setSelectedHeatmapMonth(null)}>월별 보기</button>}<div className="heatmap-scale">0% <i/> 100%</div></div></header><div className="usage-heatmap"><div className="heatmap-hours" style={{gridTemplateColumns:heatmapColumns}}>{heatmapHours.map(hour=><span key={hour}>{hour}시</span>)}</div>{heatmapRows.map(row=><button className="heatmap-row" style={{gridTemplateColumns:heatmapColumns}} key={row.label} onClick={()=>selectedHeatmapMonth===null&&setSelectedHeatmapMonth(row.month)} aria-label={`${heatmapRegion.label} ${row.label} 상세 히트맵 보기`}><b>{row.label}</b>{heatmapHours.map(hour=>{const value=row.hours[hour]||0,ratio=Math.max(0,Math.min(1,value/100));return <i key={hour} title={`${heatmapRegion.label.split(" · ")[0]} · ${selectedHeatmapMonth===null?row.label:`${selectedHeatmapMonth}월 ${row.label}`} ${hour}시 · ${heatmapMode==="abs"?"제습":"재생"} 가동률 ${value.toFixed(1)}%`} style={{backgroundColor:heatmapMode==="abs"?`hsl(${188+ratio*38} 88% ${74-ratio*30}%)`:`hsl(${8-ratio*8} 82% ${78-ratio*34}%)`,opacity:.14+ratio*.86}}/>})}</button>)}</div></article>
      {/* Sibling chart keys must be unique, even when both reset on a region change. */}
      <HeatmapDrilldown key={`heatmap:${primary.key}`} regions={summary.regions} primaryKey={primary.key} operationHours={design.operationHours}/>
      <ConcentrationChart monthly={monthly} drilldown={primary.solutionConcentrationDrilldown||[]} region={primary.label}/>
      <LdFlowDiagnostics key={`ld-flow:${primary.key}`} data={primary.ldFlowHourly} region={primary.label} reference={Number(best.regenFixedLg)||undefined} request={primary.traceRequest}/>
      <LdPerformance key={`performance:${primary.key}`} data={primary.ldPerformance} region={primary.label}/>
      <article className="chart-card decision-card"><span>DESIGN DECISION</span><h2>목표 커버율 {design.targetSolarShare}% 기준</h2><p>{Boolean(best.targetAchieved)?"입력한 목표를 만족하는 최소 집열기 면적을 찾았습니다.":"설정 조건에서 목표를 완전히 만족하지 못했습니다. 상세 결과에서 지배월과 보조열원을 확인하세요."}</p><button onClick={()=>setShowOptions(value=>!value)}>확인할 상세 결과 선택 <i>{showOptions?"−":"＋"}</i></button></article>
    </section>
    {showOptions&&<section className="result-options"><header><div><span>DETAIL OPTIONS</span><h2>추가로 확인할 결과를 선택하세요.</h2></div><button onClick={()=>setShowOptions(false)}>닫기 ×</button></header><div><button onClick={()=>{setSelectedDetail("dehum");setShowOptions(false)}}><b>01</b><strong>월별 목표·실제 제습량</strong><small>목표, 허용 최소, 실제 제습량과 달성률 비교</small><i>↓</i></button><button onClick={()=>{setSelectedDetail("unmet");setShowOptions(false)}}><b>02</b><strong>목표 제습 미충족 추이</strong><small>급기 절대습도, 평균·최대 초과량과 발생시각</small><i>↓</i></button><button onClick={()=>{setSelectedDetail("area");setShowOptions(false)}}><b>03</b><strong>집열기 면적별 재생열 커버율</strong><small>면적 후보별 실사용 커버율과 보조열원 비교</small><i>↓</i></button><button disabled><b>04</b><strong>TES 용량 및 시간별 상태</strong><small>성층화·손실·용량 산정 모델 추후 업데이트</small><i>SOON</i></button></div></section>}
    {selectedDetail&&<InlineDetail type={selectedDetail} region={primary} onClose={()=>setSelectedDetail("")} />}
  </main>;
}

function GeographicAnalysis({regions,selectedKey,onSelect,buildingArea}:{regions:CalculationRegion[];selectedKey:string;onSelect:(key:string)=>void;buildingArea:number}) {
  type MetricKey="collectorArea"|"coverage"|"dehum"|"unmet";
  const [mapMode,setMapMode]=useState<"world"|"korea">("world");
  const [metric,setMetric]=useState<MetricKey>("collectorArea");
  const metrics:Record<MetricKey,{label:string;unit:string;value:(region:CalculationRegion)=>number;digits:number}>={
    collectorArea:{label:"최소 집열기 면적",unit:"m²",value:region=>Number(region.best.collectorArea)||0,digits:0},
    coverage:{label:"월별 최저 커버율",unit:"%",value:region=>(Number(region.best.monthlyMinimumCoverage)||0)*100,digits:1},
    dehum:{label:"제습 달성률",unit:"%",value:region=>(Number(region.best.dehumidificationAchievement)||0)*100,digits:1},
    unmet:{label:"미충족 시간",unit:"h",value:region=>Number(region.best.unmetHours)||0,digits:0},
  };
  const areaPercent=(region:CalculationRegion)=>{const base=Number(region.traceRequest?.buildingArea)||buildingArea;const area=Number(region.best.collectorArea);return base>0&&Number.isFinite(area)?`${(area/base*100).toFixed(1)}%`:"—";};
  const meta=metrics[metric];
  const mapped=regions.map(region=>({region,geo:regionGeo[region.key],value:meta.value(region)})).filter(item=>item.geo&&(mapMode==="world"||item.geo.korea));
  const max=Math.max(1,...mapped.map(item=>item.value)),min=mapped.length?Math.min(...mapped.map(item=>item.value)):0;
  const radius=(value:number)=>(mapMode==="world"?6:8)+Math.sqrt(Math.max(0,value)/max)*(mapMode==="world"?10:15);
  const ranked=[...mapped].sort((a,b)=>b.value-a.value);
  const format=(value:number)=>value.toLocaleString(undefined,{minimumFractionDigits:meta.digits,maximumFractionDigits:meta.digits});
  const project=([lon,lat]:[number,number]):[number,number]=>mapMode==="world"?[(lon+180)/360*1000,(90-lat)/180*500]:[48+(lon-125.5)/(129.8-125.5)*404,28+(38.7-lat)/(38.7-33)*444];
  const labelOffsets:Record<string,[number,number]>={seoul_epw:[18,-16],incheon_tmyx:[-24,16],berlin_tmyx:[-20,-15],manila_tmy:[-19,-15]};
  return <article className="chart-card geo-card">
    <header><div><span>GEOGRAPHIC PERFORMANCE</span><h2>지역별 설계 성능 지도</h2><small>지도 표식과 순위표를 선택하면 해당 지역의 전체 결과 요약으로 전환됩니다.</small></div><div className="geo-controls"><div className="geo-map-tabs"><button className={mapMode==="world"?"selected":""} onClick={()=>setMapMode("world")}>WORLD</button><button className={mapMode==="korea"?"selected":""} onClick={()=>setMapMode("korea")}>KOREA</button></div><label>분석 지표<select value={metric} onChange={event=>setMetric(event.target.value as MetricKey)}>{Object.entries(metrics).map(([key,item])=><option value={key} key={key}>{item.label}</option>)}</select></label></div></header>
    <div className="geo-insight"><div><small>표시 지역</small><b>{mapped.length}개</b></div><div><small>최댓값</small><b>{format(max)} <i>{meta.unit}</i></b></div><div><small>최솟값</small><b>{format(min)} <i>{meta.unit}</i></b></div><p><i/><span>원의 크기는 선택 지표의 상대값이며, 정확한 값은 표식 또는 순위표에서 확인합니다.</span></p></div>
    <div className="geo-layout"><div className={`geo-map geo-map-${mapMode}`}>
      <svg viewBox={mapMode==="world"?"0 0 1000 500":"0 0 500 500"} role="img" aria-label={`${mapMode==="world"?"세계":"대한민국"} 지역별 ${meta.label} 지도`}>
        <image className="natural-earth-map" href={mapMode==="world"?"/maps/natural-earth-world.svg":"/maps/natural-earth-korea.svg"} x="0" y="0" width={mapMode==="world"?1000:500} height="500"/>
        {mapped.map(item=>{const point=project(item.geo.coordinates),offset=labelOffsets[item.region.key]||[0,-(radius(item.value)+9)],selected=item.region.key===selectedKey;return <g key={item.region.key} className={`geo-point${selected?" selected":""}`} transform={`translate(${point[0]} ${point[1]})`} onClick={()=>onSelect(item.region.key)} role="button" tabIndex={0} onKeyDown={event=>{if(event.key==="Enter"||event.key===" ")onSelect(item.region.key)}} aria-label={`${item.geo.name} ${meta.label} ${format(item.value)} ${meta.unit}`}><circle className="geo-pulse" r={radius(item.value)+7}/><circle r={radius(item.value)}/><text x={offset[0]} y={offset[1]}>{item.geo.name}</text><title>{item.geo.name} · {meta.label} {format(item.value)} {meta.unit}{metric==="collectorArea"?` · 연면적 대비 ${areaPercent(item.region)}`:""}</title></g>})}
      </svg>{!mapped.length&&<p className="geo-empty">선택한 결과에 대한민국 지역이 없습니다.</p>}<div className="geo-scale"><span>낮음</span><i/><span>높음</span></div></div>
      <aside className="geo-ranking"><header><span>REGION RANKING</span><b>{meta.label}</b></header><div>{ranked.map((item,index)=><button key={item.region.key} className={item.region.key===selectedKey?"selected":""} onClick={()=>onSelect(item.region.key)}><i>{String(index+1).padStart(2,"0")}</i><span><b>{item.geo.name}</b><small>{item.geo.country}</small></span><strong>{format(item.value)} <em>{meta.unit}</em>{metric==="collectorArea"&&<small className="geo-area-percent">연면적 대비 {areaPercent(item.region)}</small>}</strong></button>)}</div></aside>
    </div>
  </article>;
}

function HeatmapDrilldown({regions,primaryKey,operationHours}:{regions:CalculationRegion[];primaryKey:string;operationHours:number}) {
  const [regionKey,setRegionKey]=useState(primaryKey),[mode,setMode]=useState<"abs"|"reg">("abs"),[month,setMonth]=useState<number|null>(null),[week,setWeek]=useState<number|null>(null);
  const region=regions.find(item=>item.key===regionKey)||regions[0];
  const heatmap=(mode==="abs"?region.ldUsageHeatmap:region.regUsageHeatmap)||[];
  const monthData=month===null?undefined:heatmap.find(item=>item.month===month),weekData=week===null?undefined:monthData?.weeks?.find(item=>item.week===week);
  const dayNames=["월","화","수","목","금","토","일"];
  const rows=month===null?heatmap.map(item=>({label:`${item.month}월`,hours:item.hours,month:item.month,week:null})):week===null?(monthData?.weeks||[]).map(item=>({label:`${item.week}주차`,hours:item.hours,month,week:item.week})):(weekData?.days||[]).map(item=>({label:dayNames[item.day],hours:item.hours,month,week}));
  const hours=mode==="reg"||operationHours===24?Array.from({length:24},(_,hour)=>hour):Array.from({length:Math.min(operationHours,15)},(_,index)=>9+index),columns=`68px repeat(${hours.length},minmax(20px,1fr))`;
  const resetDepth=()=>{setMonth(null);setWeek(null)};
  const title=month===null?`월·시간대별 ${mode==="abs"?"제습":"재생"} 가동률`:week===null?`${month}월 주차·시간대별 ${mode==="abs"?"제습":"재생"} 가동률`:`${month}월 ${week}주차 요일·시간대별 ${mode==="abs"?"제습":"재생"} 가동률`;
  const average=rows.length&&hours.length?rows.reduce((sum,row)=>sum+hours.reduce((hourSum,hour)=>hourSum+(row.hours[hour]||0),0),0)/(rows.length*hours.length):0;
  return <article className={`chart-card heatmap-card heatmap-v2 ${mode==="reg"?"regeneration":"dehumidification"}`}><header><div><span>LD OPERATION HEATMAP</span><h2>{title}</h2><small>{month===null?(mode==="abs"?"설정한 제습 운전시간만 확대 표시합니다. 월을 눌러 상세를 확인하세요.":"운전 종료 후 재생을 포함해 24시간을 표시합니다. 월을 눌러 상세를 확인하세요."):week===null?"주차를 누르면 해당 주의 월~일 가동률을 확인할 수 있습니다.":"선택 주의 월요일부터 일요일까지 시간대별 가동률입니다."}</small></div><div className="heatmap-tools"><div className="heatmap-mode"><button className={mode==="abs"?"selected":""} onClick={()=>{setMode("abs");resetDepth()}}>제습</button><button className={mode==="reg"?"selected":""} onClick={()=>{setMode("reg");resetDepth()}}>재생</button></div>{regions.length>1&&<label>지역<select value={regionKey} onChange={event=>{setRegionKey(event.target.value);resetDepth()}}>{regions.map(item=><option value={item.key} key={item.key}>{item.label.split(" · ")[0]}</option>)}</select></label>}{week!==null&&<button onClick={()=>setWeek(null)}>주차별</button>}{month!==null&&<button onClick={resetDepth}>월별</button>}</div></header><div className="heatmap-summary"><div><small>표시 지역</small><b>{region.label.split(" · ")[0]}</b></div><div><small>평균 가동률</small><b>{average.toFixed(1)}%</b></div><div><small>표시 범위</small><b>{hours[0]}:00–{hours[hours.length-1]}:00</b></div><div className="heatmap-scale"><small>가동률</small><span>0%</span><i/><span>100%</span></div></div><div className="heatmap-scroll"><div className="heatmap-axis-caption"><b>{month===null?"월":week===null?"주차":"요일"}</b><span>시간대 (시) →</span></div><div className="usage-heatmap"><div className="heatmap-hours" style={{gridTemplateColumns:columns}}><span/>{hours.map(hour=><span key={hour}>{hour}</span>)}</div>{rows.map(row=><button className="heatmap-row" style={{gridTemplateColumns:columns}} key={row.label} onClick={()=>{if(month===null)setMonth(row.month);else if(week===null&&row.week!==null)setWeek(row.week)}}><b>{row.label}</b>{hours.map(hour=>{const value=row.hours[hour]||0,ratio=Math.max(0,Math.min(1,value/100));return <i key={hour} title={`${region.label.split(" · ")[0]} · ${row.label} ${hour}시 · ${mode==="abs"?"제습":"재생"} 가동률 ${value.toFixed(1)}%`} style={{"--heat":ratio} as React.CSSProperties}/>})}</button>)}</div></div></article>;
}

function WeatherChart({region,regions,selectedKey,onSelect}:{region:CalculationRegion;regions:CalculationRegion[];selectedKey:string;onSelect:(key:string)=>void}) {
  const [month,setMonth]=useState<number|null>(null),[day,setDay]=useState<number|null>(null);
  useEffect(()=>{setMonth(null);setDay(null)},[region]);
  const hourly=region.weatherHourly||[];
  const selected=hourly.filter(r=>r.month===month);
  const rows=month===null?(region.weatherMonthly||[]).map(r=>({...r,key:r.month,label:r.month+"월"})):day===null?Array.from(new Set(selected.map(r=>r.day))).sort((a,b)=>a-b).map(d=>{
    const hours=selected.filter(r=>r.day===d),duration=hours.reduce((s,r)=>s+r.duration,0);
    return {key:d,label:d+"일",outdoorTemp:hours.reduce((s,r)=>s+r.outdoorTemp*r.duration,0)/duration,outdoorHumidity:hours.reduce((s,r)=>s+r.outdoorHumidity*r.duration,0)/duration,irradiation:hours.reduce((s,r)=>s+r.irradiance*r.duration/1000,0)};
  }):selected.filter(r=>r.day===day).map(r=>({...r,key:r.hour,label:r.hour+"시",irradiation:r.irradiance}));
  const period=month===null?"월별":day===null?month+"월 일별":month+"월 "+day+"일 시간별";
  const solarUnit=day===null?"kWh/m²":"W/m²",averageLabel=month===null?"월평균":day===null?"일평균":"시간별";
  const drill=(key:number)=>{if(month===null){setMonth(key);setDay(null)}else if(day===null)setDay(key)};
  const canDrill=day===null&&hourly.length>0;

  const temps=rows.map(row=>Number(row.outdoorTemp)||0), humidity=rows.map(row=>Number(row.outdoorHumidity)||0), solar=rows.map(row=>Number(row.irradiation)||0);
  const bounds=(values:number[])=>{const min=Math.min(...values,0),max=Math.max(...values,1);return {min,max,range:Math.max(max-min,1)}};
  const tb=bounds(temps),hb=bounds(humidity),sb=bounds(solar);
  const leftMin=Math.floor(Math.min(...temps,...humidity,0)/5)*5;
  const leftMax=Math.max(leftMin+5,Math.ceil(Math.max(...temps,...humidity,1)/5)*5);
  const rightMax=Math.max(day===null&&month!==null?1:50,Math.ceil(Math.max(...solar,1)/(day===null&&month!==null?1:50))*(day===null&&month!==null?1:50));
  const leftTicks=Array.from({length:5},(_,index)=>leftMax-(leftMax-leftMin)*index/4);
  const rightTicks=Array.from({length:5},(_,index)=>rightMax*(4-index)/4);
  const yLeft=(value:number)=>88-(value-leftMin)/(leftMax-leftMin)*76;
  const yRight=(value:number)=>88-value/rightMax*76;
  const x=(index:number)=>rows.length>1?index/(rows.length-1)*100:50;
  const tempPoints=temps.map((value,index)=>`${x(index)},${yLeft(value)}`).join(" "),humidityPoints=humidity.map((value,index)=>`${x(index)},${yLeft(value)}`).join(" ");
  return <article className="chart-card weather-card"><header><div><span>WEATHER &amp; SOLAR INPUT</span><h2>{period} 날씨 및 일사 데이터</h2><small>{averageLabel} 외기온도·절대습도와 {day===null?"기간 누적 집열면 일사량":"집열면 일사강도"}입니다. 월 → 일 → 시간 순으로 선택하세요.</small></div>{regions.length>1&&<label className="weather-region-select">지역<select value={selectedKey} onChange={e=>onSelect(e.target.value)}>{regions.map(item=><option value={item.key} key={item.key}>{item.label.split(" · ")[0]}</option>)}</select></label>}</header><nav className="concentration-breadcrumb" aria-label="기상 그래프 기간"><button onClick={()=>{setMonth(null);setDay(null)}}>월별 전체</button>{month!==null&&<button onClick={()=>setDay(null)}>{month}월</button>}{day!==null&&<button disabled>{day}일</button>}</nav>{!hourly.length&&<p>상세 기상 추이는 설계 계산을 다시 실행하면 확인할 수 있습니다.</p>}<div className="weather-combo-legend"><span><i className="temp"/><span>외기온도<small>{averageLabel} · 왼쪽 축</small></span><b>{tb.min.toFixed(1)}–{tb.max.toFixed(1)} °C</b></span><span><i className="humidity"/><span>절대습도<small>{averageLabel} · 왼쪽 축</small></span><b>{hb.min.toFixed(1)}–{hb.max.toFixed(1)} g/kgDA</b></span><span><i className="solar"/><span>집열면 일사량<small>{day===null?"기간 누적":"시간별"} · 오른쪽 축</small></span><b>{sb.min.toFixed(0)}–{sb.max.toFixed(0)} {solarUnit}</b></span></div><div style={{overflowX:"auto"}}><div className="weather-axis-layout" style={{minWidth:month===null?700:Math.max(900,rows.length*40)}}><div className="weather-y-title">외기온도 (°C) · 절대습도 (g/kgDA)</div><div className="weather-y-ticks" aria-hidden="true">{leftTicks.map(value=><span key={value}>{Number.isInteger(value)?value:value.toFixed(1)}</span>)}</div><div className="weather-combo-plot"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label={`${region.label} 월별 날씨 및 일사 복합 그래프`}><defs><linearGradient id="weatherSolarFill" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#ff8279" stopOpacity=".42"/><stop offset="1" stopColor="#ff8279" stopOpacity=".04"/></linearGradient></defs>{[12,31,50,69,88].map(v=><line key={v} x1="0" x2="100" y1={v} y2={v} className="weather-gridline"/>)}{rows.map((_,index)=><line key={`v${index}`} x1={x(index)} x2={x(index)} y1="12" y2="88" className="weather-gridline weather-gridline-v"/>)}{solar.map((value,index)=>{const width=rows.length?32/rows.length:3;const barY=yRight(value);return <rect key={index} x={x(index)-width/2} y={barY} width={width} height={88-barY} className="weather-solar-bar"><title>{rows[index]?.label} · 일사량 {value.toFixed(1)} {solarUnit}</title></rect>})}<polyline points={tempPoints} className="weather-temp-line"/><polyline points={humidityPoints} className="weather-humidity-line"/>{temps.map((value,index)=><circle key={`t${index}`} cx={x(index)} cy={yLeft(value)} r="1.35" className="weather-temp-dot"><title>{rows[index]?.label} · 외기온도 {value.toFixed(1)} °C</title></circle>)}{humidity.map((value,index)=><circle key={`h${index}`} cx={x(index)} cy={yLeft(value)} r="1.35" className="weather-humidity-dot"><title>{rows[index]?.label} · 절대습도 {value.toFixed(1)} g/kgDA</title></circle>)}</svg><div className="weather-month-axis" style={{gridTemplateColumns:`repeat(${rows.length},1fr)`}}>{rows.map(row=><button disabled={!canDrill} onClick={()=>drill(row.key)} key={row.key}>{row.label}</button>)}</div><div className="weather-x-title">{month===null?"월":day===null?"일":"시각 (24시간)"}</div></div><div className="weather-y-ticks weather-y-ticks-right" aria-hidden="true">{rightTicks.map(value=><span key={value}>{Math.round(value)}</span>)}</div><div className="weather-y-title weather-y-title-right">집열면 일사량 ({solarUnit})</div></div></div></article>;
}

function ConcentrationChart({monthly,drilldown,region}:{monthly:Array<Record<string,number|string>>;drilldown:ConcentrationMonth[];region:string}) {
  const [selectedMonth,setSelectedMonth]=useState<number|null>(null);
  const [selectedDay,setSelectedDay]=useState<number|null>(null);
  const annualRows=monthly.map((item,index)=>({key:index+1,label:`${index+1}월`,mean:Number(item.solutionConcentrationMean)||0,min:Number(item.solutionConcentrationMin)||0,max:Number(item.solutionConcentrationMax)||0})).filter(item=>item.mean>0);
  const monthData=selectedMonth===null?undefined:drilldown.find(item=>item.month===selectedMonth);
  const dayRows=(monthData?.days||[]).map(item=>{const values=item.hours.map(hour=>Number(hour.value)).filter(Number.isFinite);return {key:item.day,label:`${item.day}일`,mean:values.reduce((sum,value)=>sum+value,0)/Math.max(values.length,1),min:Math.min(...values),max:Math.max(...values)}});
  const dayData=selectedDay===null?undefined:monthData?.days.find(item=>item.day===selectedDay);
  const hourRows=(dayData?.hours||[]).map(item=>({key:item.hour,label:`${item.hour}시`,mean:Number(item.value),min:Number(item.value),max:Number(item.value)}));
  const rows=selectedMonth===null?annualRows:selectedDay===null?dayRows:hourRows;
  useEffect(()=>{setSelectedMonth(null);setSelectedDay(null)},[region]);
  if(!rows.length)return <article className="chart-card concentration-card"><header><div><span>LD SOLUTION STATE</span><h2>월별 LiCl 농도 변화</h2></div></header><p className="chart-empty">농도 시계열 결과를 불러오는 중입니다.</p></article>;
  const rawMin=Math.min(...rows.map(item=>item.min)),rawMax=Math.max(...rows.map(item=>item.max));
  const plotMin=Math.floor((Math.min(rawMin,36.4)-.2)*10)/10,plotMax=Math.ceil((Math.max(rawMax,39)+.2)*10)/10,range=Math.max(plotMax-plotMin,.5);
  const x=(index:number)=>rows.length>1?index/(rows.length-1)*100:50,y=(value:number)=>88-(value-plotMin)/range*76;
  const ticks=Array.from({length:5},(_,index)=>plotMax-range*index/4);
  const meanPoints=rows.map((item,index)=>`${x(index)},${y(item.mean)}`).join(" ");
  const bandPoints=[...rows.map((item,index)=>`${x(index)},${y(item.max)}`),...rows.map((item,index)=>`${x(rows.length-1-index)},${y(rows[rows.length-1-index].min)}`)].join(" ");
  const areaPoints=`0,88 ${meanPoints} 100,88`;
  const title=selectedMonth===null?"월별 LiCl 농도 변화":selectedDay===null?`${selectedMonth}월 일별 LiCl 농도 변화`:`${selectedMonth}월 ${selectedDay}일 시간별 LiCl 농도 변화`;
  const description=selectedMonth===null?"월평균과 월간 최소–최대 범위 · 월을 누르면 일별 추이를 확인합니다.":selectedDay===null?"일평균과 일간 최소–최대 범위 · 일을 누르면 시간별 추이를 확인합니다.":"선택한 날의 시간별 용액탱크 LiCl 농도";
  const plotWidth=selectedMonth===null?760:selectedDay===null?Math.max(980,rows.length*42):Math.max(820,rows.length*44);
  const periodMean=rows.reduce((sum,item)=>sum+item.mean,0)/rows.length;
  const levelLabel=selectedMonth===null?"연간":selectedDay===null?`${selectedMonth}월`:`${selectedMonth}월 ${selectedDay}일`;
  const selectPoint=(key:number)=>{if(selectedMonth===null&&drilldown.some(item=>item.month===key)){setSelectedMonth(key);setSelectedDay(null)}else if(selectedMonth!==null&&selectedDay===null){setSelectedDay(key)}};
  return <article className="chart-card concentration-card"><header><div><span>LD SOLUTION STATE · {region.split(" · ")[0]}</span><h2>{title}</h2><small>{description}</small></div><nav className="concentration-breadcrumb" aria-label="농도 그래프 상세 단계"><button className={selectedMonth===null?"selected":""} onClick={()=>{setSelectedMonth(null);setSelectedDay(null)}}>연간</button>{selectedMonth!==null&&<><i>›</i><button className={selectedDay===null?"selected":""} onClick={()=>setSelectedDay(null)}>{selectedMonth}월</button></>}{selectedDay!==null&&<><i>›</i><button className="selected">{selectedDay}일</button></>}</nav></header><div className="concentration-kpis"><div><small>표시 기간</small><b>{levelLabel}</b></div><div className="primary"><small>평균 농도</small><b>{periodMean.toFixed(2)} <i>wt%</i></b></div><div><small>계산된 농도 범위</small><b>{rawMin.toFixed(2)}–{rawMax.toFixed(2)} <i>wt%</i></b></div><div><small>설정·보호 기준범위</small><b>36.4–39.0 <i>wt%</i></b></div></div><div className="concentration-chart-shell"><div className="concentration-chart-meta"><div className="concentration-legend"><span className="mean"/>평균 농도 <span className="range"/>최소–최대 <span className="valid"/>설정·보호 기준범위</div><small>포인트를 눌러 월 → 일 → 시간 순으로 확인</small></div><div className="concentration-axis-unit">LiCl 농도 · wt%</div><div className="concentration-layout"><div className="concentration-y-axis">{ticks.map(value=><span key={value} style={{top:`${y(value)}%`}}>{value.toFixed(1)}</span>)}</div><div className="concentration-plot" style={{minWidth:plotWidth}}><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label={`${region} ${title}`}><defs><linearGradient id="concentrationArea" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#4ee7f0" stopOpacity=".24"/><stop offset="100%" stopColor="#4ee7f0" stopOpacity="0"/></linearGradient></defs>{ticks.map(value=><line key={value} x1="0" x2="100" y1={y(value)} y2={y(value)} className="concentration-grid"/>)}<rect x="0" y={y(39)} width="100" height={Math.max(0,y(36.4)-y(39))} className="concentration-valid-zone"/><polygon points={areaPoints} className="concentration-area"/><polygon points={bandPoints} className="concentration-band"/><polyline points={meanPoints} className="concentration-line"/>{rows.map((item,index)=><circle tabIndex={selectedDay===null?0:undefined} role={selectedDay===null?"button":undefined} onClick={()=>selectPoint(item.key)} onKeyDown={event=>{if(event.key==="Enter"||event.key===" ")selectPoint(item.key)}} key={item.key} cx={x(index)} cy={y(item.mean)} r="1.55" className={`concentration-dot${selectedDay===null?" clickable":""}`}><title>{item.label} · 평균 {item.mean.toFixed(2)} wt% · 범위 {item.min.toFixed(2)}–{item.max.toFixed(2)} wt%</title></circle>)}</svg><div className={`concentration-x-axis axis-${selectedMonth===null?"months":selectedDay===null?"days":"hours"}`} style={{gridTemplateColumns:`repeat(${rows.length},minmax(32px,1fr))`}}>{rows.map(item=><button disabled={selectedDay!==null} onClick={()=>selectPoint(item.key)} key={item.key}><i/>{item.label}</button>)}</div><div className="concentration-x-title">{selectedMonth===null?"월":selectedDay===null?"일 (날짜)":"시각 (24시간)"}</div></div></div></div></article>;
}

function InlineDetail({type,region,onClose}:{type:"dehum"|"unmet"|"area";region:CalculationRegion;onClose:()=>void}) {
  const n=(value:unknown)=>Number(value)||0;
  const [selectedUnmetEvents,setSelectedUnmetEvents]=useState<Set<number>>(()=>new Set());
  const [traceTime,setTraceTime]=useState<string[]|null>(null);
  useEffect(()=>{setSelectedUnmetEvents(new Set());setTraceTime(null)},[type,region]);
  const toggleUnmetEvent=(index:number)=>{setTraceTime(null);setSelectedUnmetEvents(current=>{const next=new Set(current);if(next.has(index))next.delete(index);else next.add(index);return next})};
  if(type==="dehum") {const max=Math.max(1,...region.monthly.flatMap(item=>[n(item.targetDehumidification),n(item.actualDehumidification)]));const ticks=Array.from({length:5},(_,index)=>max*(4-index)/4);return <section className="inline-detail"><DetailHeader index="01" title="월별 목표·실제 제습량" region={region.label} onClose={onClose}/><div className="bar-axis-layout detail-axis-layout"><div className="bar-y-title">제습량 (kg)</div><div className="bar-y-ticks">{ticks.map(value=><span key={value}>{Math.round(value).toLocaleString()}</span>)}</div><div className="detail-dehum-chart">{region.monthly.map((item,index)=><div key={index}><div><i data-value={n(item.targetDehumidification)>0?(n(item.targetDehumidification)>=1000?`${(n(item.targetDehumidification)/1000).toFixed(1)}k`:Math.round(n(item.targetDehumidification))):undefined} style={{height:`${n(item.targetDehumidification)/max*100}%`}} title={`목표 ${n(item.targetDehumidification).toFixed(0)} kg`}/><i data-value={n(item.actualDehumidification)>0?(n(item.actualDehumidification)>=1000?`${(n(item.actualDehumidification)/1000).toFixed(1)}k`:Math.round(n(item.actualDehumidification))):undefined} style={{height:`${n(item.actualDehumidification)/max*100}%`}} title={`실제 ${n(item.actualDehumidification).toFixed(0)} kg`}/></div><span>{item.month}</span><small>{Math.round(n(item.dehumidificationAchievement)*100)}%</small></div>)}</div><div className="bar-x-title">월</div></div><div className="detail-legend"><i/>목표 제습량 <i/>실제 제습량</div></section>}
  if(type==="unmet") {
    const trend=region.unmetTrend||{};
    const events=((trend.events as Array<Record<string,unknown>>)||[]);
    const selectedIndex=Array.from(selectedUnmetEvents).at(-1);
    const selectedTime=selectedIndex===undefined?null:String(events[selectedIndex]?.time||"");
    const concentrationByTime=new Map<string,number>();
    (region.solutionConcentrationDrilldown||[]).forEach(month=>month.days.forEach(day=>day.hours.forEach(hour=>concentrationByTime.set(`${String(month.month).padStart(2,"0")}-${String(day.day).padStart(2,"0")} ${String(hour.hour).padStart(2,"0")}`,hour.value))));
    const condition=(value:unknown,unit:string)=>value===null||value===undefined||!Number.isFinite(Number(value))?"—":Number(value).toFixed(unit?1:2)+unit;
    const eventConcentration=(item:Record<string,unknown>)=>{
      const direct=Number(item.solutionConcentration);
      if(Number.isFinite(direct)&&direct>0)return direct;
      const time=String(item.time||"");
      return concentrationByTime.get(`${time.slice(5,10)} ${time.slice(11,13)}`)??0;
    };
    const accepted=n(region.best.acceptedUpperHumidity);
    const averageSupply=accepted+n(trend.averageHumidityExcess);
    const values=events.map(item=>n(item.supplyHumidity));
    const plotMin=Math.max(0,Math.floor((Math.min(accepted,...values)-.5)*2)/2);
    const plotMax=Math.max(plotMin+1,Math.ceil((Math.max(averageSupply,...values)+.5)*2)/2);
    const range=plotMax-plotMin;
    const y=(value:number)=>(value-plotMin)/range*96+2;
    const x=(index:number)=>events.length>1?1.5+index/(events.length-1)*97:50;
    const ticks=Array.from({length:5},(_,i)=>plotMax-range*i/4);
    const xIndexes=events.length?Array.from(new Set([0,Math.round((events.length-1)/3),Math.round((events.length-1)*2/3),events.length-1])):[];
    return <section className="inline-detail"><DetailHeader index="02" title="목표 제습 미충족 추이" region={region.label} onClose={onClose}/><div className="trace-action"><div><p id="trace-help">{!region.traceRequest&&"현재 연간 자료에는 내부 시간단계 추적값이 게시되지 않아 상세 재계산은 비활성화했습니다. 시간별 상태는 아래에서 확인할 수 있습니다. "}아래 점 또는 표의 행을 선택한 뒤 버튼을 누르면, 선택한 시간의 앞뒤 30분을 포함해 내부 계산을 수행하고 60초 단위로 집계합니다. 연속되거나 겹치는 구간은 합쳐 중복을 제거합니다. 예: 14시·15시 선택 → 13:30~16:30. 떨어진 구간은 별도로 표시합니다.</p><strong aria-live="polite">{selectedTime?"선택 "+selectedUnmetEvents.size+"개 · "+region.label:"먼저 분석할 점을 선택하세요."}</strong></div><button type="button" disabled={!selectedTime||!region.traceRequest} aria-describedby="trace-help" onClick={()=>setTraceTime(Array.from(selectedUnmetEvents).map(index=>String(events[index].time)).sort())}>선택 시점의 60초별 상세 계산</button></div><div className="unmet-summary"><div><b>{n(trend.totalHours).toFixed(1)} h</b><small>상한 초과시간</small></div><div><b>{n(trend.averageHumidityExcess).toFixed(2)} g/kgDA</b><small>평균 초과량</small></div><div><b>{n(trend.maxHumidityExcess).toFixed(2)} g/kgDA</b><small>최대 초과량</small></div></div><div className="unmet-chart"><div className="unmet-y-title">급기 절대습도 (g/kgDA)</div><div className="unmet-y-axis">{ticks.map(tick=><span key={tick} style={{bottom:`${y(tick)}%`}}>{tick.toFixed(1)}</span>)}</div><div className="unmet-points">{ticks.map(tick=><em key={tick} style={{bottom:`${y(tick)}%`}}/>)}{events.map((item,index)=><button type="button" key={index} className={selectedUnmetEvents.has(index)?"selected":""} aria-pressed={selectedUnmetEvents.has(index)} aria-label={`${item.time} 급기 절대습도 ${n(item.supplyHumidity).toFixed(2)} g/kgDA`} title={`${item.time} · ${n(item.supplyHumidity).toFixed(2)} g/kgDA`} onClick={()=>toggleUnmetEvent(index)} style={{left:`${x(index)}%`,bottom:`${y(n(item.supplyHumidity))}%`}}/>)}<span className="unmet-upper-line" style={{bottom:`${y(accepted)}%`}}>허용상한 {accepted.toFixed(1)} g/kgDA</span><span className="unmet-average-line" style={{bottom:`${y(averageSupply)}%`}}>미충족 평균 {averageSupply.toFixed(2)} g/kgDA</span></div><div className="unmet-x-axis">{xIndexes.map(index=><span key={index} style={{left:`${x(index)}%`}}>{String(events[index]?.time||"").slice(5,16)}</span>)}</div><div className="unmet-x-title">발생 시각 (월-일 시:분)</div></div>{traceTime&&<SubstepTrace key={traceTime.join(",")} request={region.traceRequest} time={traceTime[0]} times={traceTime}/>}<p className="ld-event-note">LD 조건은 해당 시간 중 실제 가동 구간 기준입니다. 제습 L/G·용액온도 및 재생 용액온도는 가동시간 가중평균, 재생 L/G는 누적 용액·공기 질량비입니다. 정지 또는 이전 결과의 미기록 값은 —로 표시합니다. 표를 좌우로 밀어 운전조건을 확인하세요.</p><div className="event-table event-table-detailed"><div><b>발생시각</b><b>외기조건</b><b>LiCl 농도</b><b>급기 절대습도</b><b>상한 초과</b><b>제습 L/G</b><b>재생 L/G</b><b>제습 용액온도</b><b>재생 용액온도</b></div>{events.map((item,index)=><button type="button" key={index} className={selectedUnmetEvents.has(index)?"selected":""} aria-pressed={selectedUnmetEvents.has(index)} onClick={()=>toggleUnmetEvent(index)}><span>{String(item.time||"").slice(5)}</span><span className="outdoor-condition"><b>{n(item.outdoorTemp).toFixed(1)} °C</b><small>{n(item.outdoorHumidity).toFixed(2)} g/kgDA</small></span><span>{eventConcentration(item)>0?`${eventConcentration(item).toFixed(2)} wt%`:"–"}</span><span>{n(item.supplyHumidity).toFixed(2)} g/kgDA</span><span>+{n(item.humidityExcess).toFixed(2)}</span><span>{condition(item.absLg,"")}</span><span>{condition(item.regLg,"")}</span><span>{condition(item.absTemp," ℃")}</span><span>{condition(item.regTemp," ℃")}</span></button>)}</div></section>;
  }
  const candidates=region.areaResults||[];const maxArea=Math.max(1,...candidates.map(item=>n(item.collectorArea)));return <section className="inline-detail"><DetailHeader index="03" title="집열기 면적별 재생열 커버율" region={region.label} onClose={onClose}/><div className="area-detail-bars">{candidates.map((item,index)=><div key={index}><span>{n(item.collectorArea).toLocaleString()} m²</span><i><b style={{width:`${n(item.monthlyMinimumCoverage)*100}%`}}/></i><strong>{(n(item.monthlyMinimumCoverage)*100).toFixed(1)}%</strong><small style={{width:`${n(item.collectorArea)/maxArea*100}%`}}/></div>)}</div></section>;
}
function DetailHeader({index,title,region,onClose}:{index:string;title:string;region:string;onClose:()=>void}) {return <header className="inline-detail-heading"><div><span>DETAIL {index} · {region}</span><h2>{title}</h2></div><button onClick={onClose}>닫기 ×</button></header>}
function NumberField({label,unit,value,step,min,max,onChange}:{label:string;unit:string;value:number;step:number;min?:number;max?:number;onChange:(v:number)=>void}) {const invalid=(min!==undefined&&value<min)||(max!==undefined&&value>max);return <label className={invalid?"field-invalid":""}>{label}<span className="number-wrap"><input type="number" value={value} step={step} min={min} max={max} onChange={e=>onChange(Number(e.target.value))} onBlur={()=>onChange(Math.min(max??Infinity,Math.max(min??-Infinity,value)))}/><i>{unit}</i></span>{invalid&&<small>{min}–{max} 범위로 입력</small>}</label>; }
