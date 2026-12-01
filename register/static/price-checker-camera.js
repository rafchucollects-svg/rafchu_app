'use strict';

function paintCheckerCamera(ui,host) {
  const camera=ui.camera;
  if(host.querySelector('[data-camera-view]')) return;
  host.innerHTML='<h2>Price-check camera</h2><p>Frame one ungraded card and tap Scan now to check its photo. Cardmarket listings use '+esc(camera.condition)+' condition.</p>'+
    '<div class="pc-scan-actions">'+scanButton('capture-camera','Scan now','primary')+'<button type="button" class="btn primary" data-scan-action="next-photo" hidden>Next photo</button>'+scanButton('stop-camera','Stop camera')+'</div>'+
    '<div data-camera-choices class="pc-scan-actions" hidden></div>'+
    '<div class="pc-camera" data-camera-view><video muted playsinline aria-label="Live camera preview"></video>'+
    '<div class="pc-camera-guide" data-camera-guide><output data-camera-label aria-live="polite"></output></div></div>';
  camera.video=host.querySelector('video');
  camera.capture=host.querySelector('[data-scan-action=capture-camera]');
  camera.next=host.querySelector('[data-scan-action=next-photo]');
  camera.capture.disabled=true;
  camera.guide=host.querySelector('[data-camera-guide]');
  camera.label=host.querySelector('[data-camera-label]');
  camera.choices=host.querySelector('[data-camera-choices]');
  camera.label.textContent='Starting camera…';
}

function stopCheckerCamera(ui,message) {
  const camera=ui.camera;
  if(!camera) return;
  ui.camera=null;
  clearInterval(camera.timer);
  clearCameraView(camera);
  camera.stream?.getTracks().forEach(track=>track.stop());
  if(camera.video) camera.video.srcObject=null;
  if(message) {
    ui.scanMessage=message;
    if(checkerActive(ui)) {paintCheckerScan(ui);paintScanTotals(ui);}
  }
}

function cameraCrop(video) {
  const width=video.videoWidth,height=video.videoHeight;
  const w=Math.min(width*0.85,height*0.82*5/7), h=w*7/5;
  return [(width-w)/2,(height-h)/2,w,h];
}

function paintCameraLabel(camera,message) {
  if(camera.label.textContent===message) return;
  camera.label.classList?.toggle('pc-camera-amount',message.includes('\n'));
  camera.label.textContent=message;
}

function cameraStatus(camera,message) {
  paintCameraLabel(camera,message);
}

function cameraChoice(camera,message,labels) {
  cameraStatus(camera,message);
  const id=newActionToken();
  camera.choices.innerHTML=labels.map((label,i)=>'<button type="button" class="btn secondary" '+
    'data-scan-action="camera-choice" data-camera-choice="'+esc(id)+'" data-option="'+i+'">'+esc(label)+'</button>').join('');
  camera.choices.hidden=false;
  return new Promise(resolve=>{camera.choice={id,resolve,count:labels.length};});
}

function finishCameraChoice(camera,index=null) {
  if(!camera.choice) return;
  camera.choice.resolve(index);
  camera.choice=null;camera.choices.hidden=true;camera.choices.innerHTML='';
}

function selectCameraChoice(ui,button) {
  const camera=ui.camera,choice=camera?.choice;
  if(!choice || choice.id!==button.dataset.cameraChoice) return;
  const index=Number(button.dataset.option);
  if(ui.camera===camera && camera.choice===choice &&
      Number.isInteger(index) && index>=0 && index<choice.count) finishCameraChoice(camera,index);
}

function cameraPrinting(item) {
  return [item.name,checkerNumber(item),item.set_name,item.language].filter(Boolean).join(' · ');
}

async function cameraCall(camera,path,body,token) {
  const request=new AbortController();
  camera.request=request;
  camera.requestPath=path;
  const timeout=setTimeout(()=>request.abort(),35000);
  try {
    const result=await call(path,body,token,request.signal);
    if(request.signal.aborted) throw Error();
    return result;
  } catch(error) {
    if(request.signal.aborted) throw Error('The store took too long to respond. Take another photo to retry.');
    throw error;
  } finally {
    clearTimeout(timeout);
    if(camera.request===request) {camera.request=null;camera.requestPath=null;}
  }
}

function cameraQuotePrice(line,quote) {
  const low=quote?.condition_low;
  if(freshBuyIn(quote) && low?.currency==='EUR' && low.condition===line.condition &&
      Number.isSafeInteger(low.low_cents) && low.low_cents>0 && low.source) {
    return money(low.low_cents)+'\nCardmarket '+line.condition+' low via '+low.source;
  }
  if(freshBuyIn(quote) && Number.isSafeInteger(quote.live?.lowest_cents) && quote.live.lowest_cents>0) {
    return money(quote.live.lowest_cents)+'\nCardmarket '+line.condition+' listing low';
  }
  return '';
}

function cameraMarketReference(quote) {
  if(!freshBuyIn(quote)) return null;
  const now=Date.now(),hour=3600000;
  const guide=cameraGuideReference(quote.guide);
  if(guide) return guide;
  const market=quote.tcgplayer, marketDate=buyInTime(market?.as_of);
  if(market?.status!=='available' || market.currency!=='USD' || !Number.isSafeInteger(market.market_cents) ||
      market.market_cents<=0 || !(marketDate>0 && marketDate<=now && now<marketDate+72*hour)) return null;
  const usd='USD '+(market.market_cents/100).toFixed(2);
  const source='TCGplayer US market · All conditions', expires=marketDate+72*hour;
  const fxDate=buyInTime(market.fx?.as_of), fxExpires=fxDate+8*24*hour;
  if(market.fx?.source==='European Central Bank' && fxDate>0 && fxDate<=now && now<fxExpires &&
      Number.isSafeInteger(market.eur_cents) && market.eur_cents>0) {
    return {text:money(market.eur_cents)+' reference\n'+source+' · '+usd,expires:Math.min(expires,fxExpires)};
  }
  return {text:usd+' reference\n'+source,expires};
}

function cameraGuideReference(guide) {
  const expires=checkerGuideExpiry(guide);
  if(!expires || !Number.isSafeInteger(guide.trend_cents) || guide.trend_cents<=0) return null;
  return {text:money(guide.trend_cents)+' guide\nCardmarket daily trend · All conditions',expires};
}

function watchCameraQuote(camera,line,quote,active,assumedFinish) {
  const title=[cameraPrinting(line.item),line.finish+(assumedFinish?' (assumed)':''),line.variant].filter(Boolean).join(' · ');
  const quoteId=quote.quote_id;
  let attempts=0;
  function paint(current) {
    if(!active()) return;
    const price=cameraQuotePrice(line,current);
    const pending=!price && quoteId && freshBuyIn(current) && current.status==='pending' && attempts<6;
    camera.expiresAt=buyInTime(current.expires_at);
    const listing=pending?'Checking for a '+line.condition+' listing…':'No current '+line.condition+' listing price available';
    const reference=price?null:cameraMarketReference(current);
    if(price) cameraStatus(camera,price+'\n'+title);
    else if(reference) {
      camera.expiresAt=Math.min(camera.expiresAt,reference.expires);
      cameraStatus(camera,reference.text+'\n'+title+' · '+listing);
    } else cameraStatus(camera,title+' · '+listing);
    if(pending) camera.quoteTimer=setTimeout(refresh,5000);
  }
  async function refresh() {
    if(!active()) return;
    attempts++;
    try {
      const updated=await cameraCall(camera,'/api/buy-in/quote?'+new URLSearchParams({id:quoteId}));
      if(!active() || updated.quote_id!==quoteId) return;
      quote=updated;
    } catch(error) {
      if(!active()) return;
      if([401,403,404,429].includes(error.status)) attempts=6;
    }
    paint(quote);
  }
  paint(quote);
}

async function cameraCheckCard(ui,camera,frame,version) {
  const active=()=>checkerActive(ui) && !document.hidden && !checkerLocked(ui) && ui.camera===camera && camera.version===version;
  const show=message=>{if(active()) cameraStatus(camera,message);};
  let preview,quoteArrived=false,listingStatus;
  function showPreview() {
    if(!active() || quoteArrived || !preview || preview.expires<=Date.now()) return false;
    camera.expiresAt=preview.expires;
    show(preview.text+'\n'+listingStatus);
    return true;
  }
  try {
    show('Reading card…');
    const result=await cameraCall(camera,'/api/price-checker/scan',{photo:frame});
    if(!active()) return;
    if(result.cards.length!==1 || result.cards[0].quantity!==1) {
      show([result.notice,'Take another photo with one readable card in the guide.'].filter(Boolean).join(' '));return;
    }
    const [row]=checkerScanRows(result.cards,camera.condition);
    if(row.kind==='graded') {show(row.reading+' · Graded card. Use the graded price checker.');return;}
    if(!row.candidates.length) {show(row.reading+' · No catalogue match. Take another photo focused on the name and number.');return;}
    let printing=0;
    if(!row.auto || !scanReady(row)) {
      printing=await cameraChoice(camera,['Read '+row.reading+'.',result.cards[0].note,
        'Confirm the ungraded printing in your hand.'].filter(Boolean).join(' '),
        row.candidates.map(item=>'Confirm '+cameraPrinting(item)));
      if(printing===null || !active()) return;
    }
    const line=checkerNewLine(row.candidates[printing]);
    line.condition=camera.condition;line.finish=row.finish;
    show(cameraPrinting(line.item)+' · Looking up '+line.condition+' price…');
    line.products=await cameraCall(camera,'/api/buy-in/products',{catalog_id:line.item.id});
    if(!active()) return;
    const finishes=line.products.finishes || [];
    if(row.assumedFinish && finishes.length===1) line.finish=finishes[0];
    else if(row.assumedFinish || (finishes.length && !finishes.includes(line.finish))) {
      const options=finishes.length?finishes:checkerFinishes;
      const choice=await cameraChoice(camera,cameraPrinting(line.item)+' · Choose the finish on this copy.',options);
      if(choice===null || !active()) return;
      line.finish=options[choice];row.assumedFinish=false;
    }
    checkerPickEdition(line);
    if(checkerNeedsEdition(line)) {
      const options=line.products.candidates.filter(p=>p.finish===line.finish);
      const choice=await cameraChoice(camera,cameraPrinting(line.item)+' · Choose the physical edition.',
        options.map(p=>[p.label || p.variant || line.finish,p.cardmarket_id?'#'+p.cardmarket_id:''].filter(Boolean).join(' · ')));
      if(choice===null || !active()) return;
      line.edition=choice;line.variant=options[choice].variant || '';line.cardmarket_id=String(options[choice].cardmarket_id || '');
    }
    const title=[cameraPrinting(line.item),line.finish+(row.assumedFinish?' (assumed)':''),line.variant].filter(Boolean).join(' · ');
    listingStatus='Checking '+line.condition+' listings…';
    checkerReadGuide(line).then(guide=>{
      const ref=cameraGuideReference(guide);
      if(ref) {preview={text:ref.text+' · '+dateFmt(guide.as_of)+'\n'+title,expires:ref.expires};showPreview();}
    });
    const quote=await cameraCall(camera,'/api/buy-in/quotes',checkerPayload(line),line.token);
    quoteArrived=true;
    if(!active()) return;
    watchCameraQuote(camera,line,quote,active,row.assumedFinish);
  } catch(error) {
    if(!active()) return;
    if([401,403,429].includes(error.status)) stopCheckerCamera(ui,error.message);
    else {
      listingStatus=error.message || 'Price check unavailable.';
      if(!showPreview()) show(listingStatus);
    }
  } finally {if(camera.version===version) camera.busy=false;}
}

function clearCameraView(camera) {
  clearTimeout(camera.quoteTimer);
  finishCameraChoice(camera);
  camera.version++;
  camera.request?.abort();
  camera.expiresAt=null;camera.busy=false;
}

function cameraGuide(camera) {
  const video=camera.video;
  if(!video.videoWidth || !video.videoHeight) return;
  const crop=cameraCrop(video);
  camera.guide.style.width=(100*crop[2]/video.videoWidth)+'%';
  camera.guide.style.height=(100*crop[3]/video.videoHeight)+'%';
  return crop;
}

function captureCheckerPhoto(ui) {
  const camera=ui.camera;
  if(!camera || camera.captured || !checkerActive(ui) || checkerLocked(ui) || document.hidden) return;
  const video=camera.video,crop=cameraGuide(camera);
  if(!crop || video.readyState<2) return;
  video.pause();
  const frame=document.createElement('canvas'),scale=Math.min(1,960/crop[3]);
  frame.width=Math.max(1,Math.round(crop[2]*scale));frame.height=Math.max(1,Math.round(crop[3]*scale));
  try {
    frame.getContext('2d').drawImage(video,...crop,0,0,frame.width,frame.height);
    const jpeg=scanJpeg(frame,frame.width,frame.height);
    camera.captured=true;camera.capture.hidden=true;camera.next.hidden=false;
    camera.busy=true;
    cameraCheckCard(ui,camera,jpeg,camera.version);
  } finally {frame.width=frame.height=1;}
}

async function nextCheckerPhoto(ui) {
  const camera=ui.camera;
  if(!camera?.captured || !checkerActive(ui) || checkerLocked(ui)) return;
  clearCameraView(camera);
  camera.captured=false;camera.capture.disabled=true;camera.capture.hidden=false;camera.next.hidden=true;
  cameraStatus(camera,'Frame one card and tap Scan now.');
  try {
    await camera.video.play();
    if(ui.camera===camera) camera.capture.disabled=false;
  } catch {if(ui.camera===camera) stopCheckerCamera(ui,'Could not resume the camera. Take a photo instead.');}
}

async function startCheckerCamera(ui) {
  if(ui.intake || state.demo || !checkerActive(ui) || checkerLocked(ui) || ui.camera || ui.scanJob || ui.draft.scanReview?.cards.length) return;
  if(!globalThis.navigator?.mediaDevices?.getUserMedia) {
    ui.scanMessage='Live camera access is unavailable in this browser. Use Take photo or Choose photo.';
    paintCheckerScan(ui);return;
  }
  const camera={condition:scanDefaultCondition(ui),version:0};
  ui.camera=camera;ui.scanMessage='';
  paintCheckerScan(ui);paintScanTotals(ui);
  try {
    const stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'},
      width:{ideal:1920},height:{ideal:1080}},audio:false});
    if(ui.camera!==camera) {stream.getTracks().forEach(track=>track.stop());return;}
    camera.stream=stream;
    if(!checkerActive(ui) || document.hidden || checkerLocked(ui)) {stopCheckerCamera(ui,'Camera stopped.');return;}
    camera.video.srcObject=stream;
    for(const track of stream.getVideoTracks()) track.addEventListener('ended',()=>{
      if(ui.camera===camera) stopCheckerCamera(ui,'Camera disconnected.');
    },{once:true});
    await camera.video.play();
    if(ui.camera!==camera) return;
    cameraGuide(camera);
    camera.video.addEventListener('resize',()=>cameraGuide(camera));
    camera.capture.disabled=false;
    cameraStatus(camera,'Frame one card and tap Scan now.');
    camera.timer=setInterval(()=>{
      if(camera.expiresAt && Date.now()>=camera.expiresAt) {
        camera.expiresAt=null;
        cameraStatus(camera,'Price expired. Take another photo to check again.');
      }
    },1000);
  } catch(error) {
    if(ui.camera===camera) stopCheckerCamera(ui,error.name==='NotAllowedError'?
      'Camera permission was declined. Use Take photo or Choose photo.':'Could not start the camera. Check the camera connection or use a photo.');
  }
}

document.addEventListener('visibilitychange',()=>{
  if(document.hidden && checkerSession?.camera) stopCheckerCamera(checkerSession,'Camera stopped.');
});
globalThis.addEventListener?.('pagehide',()=>{
  if(checkerSession?.camera) stopCheckerCamera(checkerSession,'Camera stopped.');
});
