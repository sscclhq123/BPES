// Annual analysis on request for weather files, building values or settings
// that have no stored design. One request = one supply temperature.
export type AnnualResult = {best:Record<string,number|string|boolean>;[key:string]:unknown};
type Answer = {status:"complete"|"infeasible"|"continue"|"busy";installedModules?:number;reason?:string;result?:AnnualResult;error?:string};
type Candidate = {regenTemp:number;tesSupplyTemp:number;status:string;collectorArea?:number;monthlyMinimumCoverage?:number;heatingKWh?:number;humidityUnmetHours?:number;reason?:string};
export type UploadedWeather = {name:string;encoding:"gzip";data:string;latitude:number;longitude:number;timezone:number};

export const isEpw = (file:File|null) => Boolean(file?.name.toLowerCase().endsWith(".epw"));

export async function packWeather(file:File,site:{latitude:number;longitude:number;timezone:number}):Promise<UploadedWeather> {
  const packed=new Uint8Array(await new Response(file.stream().pipeThrough(new CompressionStream("gzip"))).arrayBuffer());
  if(packed.length>3_000_000)throw new Error("기상파일이 너무 큽니다. 한 지점의 1년 시간별 자료만 선택하세요.");
  let binary="";
  for(let i=0;i<packed.length;i+=32768)binary+=String.fromCharCode(...packed.subarray(i,i+32768));
  return {name:file.name,encoding:"gzip",data:btoa(binary),...site};
}

async function runTemperature(payload:Record<string,unknown>,temperature:number,report:(text:string)=>void):Promise<Answer> {
  let installedModules:number|undefined;
  let waits=0;
  for(let run=1;run<=20;){
    report(run===1?"연간 해석 중":`모듈 수 조정 후 다시 해석 중(${run}회)`);
    const response=await fetch("/api/custom-annual",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({...payload,regenTemp:temperature,tesSupplyTemp:temperature+5,...(installedModules?{installedModules}:{})})});
    let answer:Answer;
    try{answer=await response.json() as Answer;}
    catch{throw new Error(response.status===504?"연간 해석이 웹 제한시간 안에 끝나지 않았습니다.":`계산 서버가 응답하지 않았습니다(${response.status}).`);}
    if(!response.ok||answer.error)throw new Error(answer.error||"연간 해석에 실패했습니다.");
    if(answer.status==="busy"){
      if(++waits>90)throw new Error("다른 계산이 끝나지 않았습니다. 잠시 뒤 다시 시도하세요.");
      report("앞선 계산을 기다리는 중");
      await new Promise(resolve=>setTimeout(resolve,8000));
      continue;
    }
    if(answer.status!=="continue")return answer;
    installedModules=answer.installedModules;
    run++;
  }
  throw new Error("재생기 모듈 수가 수렴하지 않았습니다. 입력조건을 확인하세요.");
}

/** Same rule as backend/regional_temperature.py: smallest area, then lower temperature. */
export async function annualDesign(payload:Record<string,unknown>,temperatures:number[],automatic:boolean,report:(text:string)=>void) {
  const states=temperatures.map(t=>`${t}°C 준비`);
  const show=()=>report(states.join(" · "));
  const answers=await Promise.all(temperatures.map(async(temperature,index)=>{
    const answer=await runTemperature(payload,temperature,text=>{states[index]=`${temperature}°C ${text}`;show();});
    states[index]=`${temperature}°C ${answer.status==="complete"?"완료":"산정 불가"}`;show();
    return answer;
  }));
  const rows:Candidate[]=[];
  const eligible:Array<{area:number;temperature:number;result:AnnualResult}>=[];
  answers.forEach((answer,index)=>{
    const temperature=temperatures[index],row={regenTemp:temperature,tesSupplyTemp:temperature+5};
    if(answer.status!=="complete"||!answer.result){rows.push({...row,status:"infeasible",reason:answer.reason||"산정 불가"});return;}
    const best=answer.result.best,area=Number(best.collectorArea);
    if(!Number.isFinite(area)||area<0)throw new Error("집열기 면적 계산 결과가 올바르지 않습니다.");
    const meets=best.targetAchieved===true;
    rows.push({...row,status:meets?"eligible":"coverage-unmet",collectorArea:area,monthlyMinimumCoverage:Number(best.monthlyMinimumCoverage),heatingKWh:Number(best.regenNeed),humidityUnmetHours:Number(best.unmetHours)});
    if(meets||!automatic)eligible.push({area,temperature,result:answer.result});
  });
  if(!eligible.length)throw new Error(rows.map(r=>`${r.regenTemp}°C: ${r.reason||"목표 커버율 미충족"}`).join(" / "));
  const chosen=eligible.reduce((a,b)=>b.area<a.area||(b.area===a.area&&b.temperature<a.temperature)?b:a);
  return {...chosen.result,temperatureSelection:automatic
    ?{mode:"regional-min-area",selectedRegenTemp:chosen.temperature,selectedTesSupplyTemp:chosen.temperature+5,candidates:rows,note:"세 온도 후보의 집열기 면적 비교이며 팬·펌프·보조열원 비용의 종합 최적화는 아닙니다."}
    :{mode:"manual",selectedRegenTemp:chosen.temperature,selectedTesSupplyTemp:chosen.temperature+5,candidates:[]}};
}