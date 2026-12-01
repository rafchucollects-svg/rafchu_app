'use strict';

let qrDecoderLoading, cameraGeneration = 0, cameraReset;
const cameraAvailable = () => Boolean(navigator.mediaDevices?.getUserMedia);

async function localQrDecoder() {
  if (typeof window.jsQR === 'function') return window.jsQR;
  if (!qrDecoderLoading) {
    qrDecoderLoading = new Promise((resolve,reject) => {
      const script = document.createElement('script');
      script.src = '/static/vendor/jsqr-1.4.0/jsQR.js';
      script.onload = () => resolve(window.jsQR);
      script.onerror = () => { qrDecoderLoading = null; script.remove(); reject(Error('Could not load the local QR reader.')); };
      document.head.append(script);
    });
  }
  return qrDecoderLoading;
}
function labelContrast(pixels) {
  // Otsu's threshold gives uniformly lit thermal labels a second reading when
  // a camera's softened module edges defeat the decoder's adaptive threshold.
  const bins=new Uint32Array(256),length=pixels.length/4;
  let total=0;
  for (let i=0;i<pixels.length;i+=4) {
    const shade=(77*pixels[i]+150*pixels[i+1]+29*pixels[i+2])>>>8;
    bins[shade]++;total+=shade;
  }
  let weight=0,sum=0,best=0,threshold=0;
  for(let v=0;v<255;v++) {
    weight+=bins[v];sum+=v*bins[v];
    if (!weight || weight===length) continue;
    const difference=sum/weight-(total-sum)/(length-weight);
    const variance=weight*(length-weight)*difference*difference;
    if (variance>best) {best=variance;threshold=v;}
  }
  if (!best) return false;
  for (let i=0;i<pixels.length;i+=4) {
    const shade=(77*pixels[i]+150*pixels[i+1]+29*pixels[i+2])>>>8;
    pixels[i]=pixels[i+1]=pixels[i+2]=shade<=threshold?0:255;
  }
  return true;
}
async function makeLabelDecoder(maxSide,photo=false) {
  let native;
  if (window.BarcodeDetector) {
    try { native = new BarcodeDetector({formats:['qr_code']}); } catch {}
  }
  const canvas = document.createElement('canvas');
  const context = canvas.getContext('2d',{willReadFrequently:true});
  let frames=0;
  return async (image,width,height) => {
    if (!width || !height) return '';
    frames++;
    if (native) {
      let hits;
      try { hits=await native.detect(image); }
      catch { native = null; }
      if (hits?.length) {
        const recognized=new Map();
        for (const hit of hits) {
          if (typeof hit.rawValue!=='string' || !hit.rawValue) continue;
          try {recognized.set(shelfCardId(hit.rawValue),hit.rawValue);} catch {}
        }
        if (recognized.size>1) {
          const error=Error('More than one inventory label is visible. Scan one copy at a time.');
          error.ambiguousLabels=true;
          throw error;
        }
        if (recognized.size===1) return recognized.values().next().value;
      }
      // Give a moving camera the lightweight native detector between local attempts.
      if (native && !photo && frames%3!==1) return '';
    }
    const side=Math.max(width,height),scale=Math.min(1,maxSide/side);
    const scales=[scale];
    if (photo) scales.push(side*scale<720?Math.min(1.45*scale,maxSide/side):scale*.8);
    const decode = await localQrDecoder();
    for (const ratio of scales) {
      const w=Math.max(1,Math.round(width*ratio)),h=Math.max(1,Math.round(height*ratio));
      if (canvas.width!==w || canvas.height!==h) {canvas.width=w;canvas.height=h;}
      context.drawImage(image,0,0,w,h);
      const pixels=context.getImageData(0,0,w,h).data;
      const first=decode(pixels,w,h,{inversionAttempts:'dontInvert'});
      if (first?.data) return first.data;
      if ((photo || frames%4===1) && labelContrast(pixels)) {
        const second=decode(pixels,w,h,{inversionAttempts:'dontInvert'});
        if (second?.data) return second.data;
      }
    }
    return '';
  };
}
function stopCamera() {
  cameraGeneration++;
  if (cameraStream) cameraStream.getTracks().forEach(track => track.stop());
  cameraStream=null;
  const reset=cameraReset;
  cameraReset=null;
  if (reset) reset();
}
async function useCamera(onCode = id => cardDetail(id), options={}) {
  const video = options.video || dialog.querySelector('video');
  if (!video) return;
  stopCamera();
  const generation = cameraGeneration;
  cameraReset=()=>{video.hidden=true;video.srcObject=null;options.onStop?.();};
  let lastCode='';
  try {
    const decode = await makeLabelDecoder(960);
    const stream = await navigator.mediaDevices.getUserMedia({video:{facingMode:'environment'},audio:false});
    if (generation!==cameraGeneration || !dialog.open || !video.isConnected) {
      stream.getTracks().forEach(track => track.stop());return;
    }
    cameraStream=stream;video.srcObject=stream;video.hidden=false;
    await video.play();
    const tick = async () => {
      if (generation!==cameraGeneration || !dialog.open) return;
      try {
        const code=await decode(video,video.videoWidth,video.videoHeight);
        if (generation!==cameraGeneration || !dialog.open) return;
        if (code) {
          let id;
          try {id=shelfCardId(code);}
          catch (error) {
            if (!options.continuous) throw error;
            options.onHint?.('Aim at one Keep inventory sticker.');
            setTimeout(tick,240);
            return;
          }
          if (!options.continuous) {stopCamera();await onCode(id);return;}
          // A stationary label remains in successive video frames. Only another
          // serial or a deliberate scanner restart begins a new physical observation.
          if (id!==lastCode) {lastCode=id;await onCode(id);}
        }
        if (generation!==cameraGeneration || !dialog.open) return;
        setTimeout(tick,240);
      } catch(error) {
        if (options.continuous && error.ambiguousLabels && generation===cameraGeneration && dialog.open) {
          options.onHint?.(error.message);
          setTimeout(tick,240);
          return;
        }
        if (generation===cameraGeneration) stopCamera();
        if (video.isConnected && dialog.open) formError(dialog,error.message || 'Could not read the label.');
      }
    };
    tick();
  } catch {
    if (generation===cameraGeneration) {
      stopCamera();
      formError(dialog,'Camera unavailable. Choose a label photo, use a handheld scanner or enter the inventory ID.');
    }
  }
}
function liveLabelField(name,continuous=false) {
  if (!cameraAvailable()) return '';
  return '<div class="wide"><button type="button" class="btn secondary" data-field-camera="'+esc(name)+'"'+
    (continuous?' data-continuous':'')+'>'+ (continuous?'Count with camera':'Scan with camera')+
    '</button><video id="camera" muted playsinline hidden></video><small role="status" data-field-camera-status></small></div>';
}
async function startLabelField(button) {
  if (button.dataset.scanning) {stopCamera();return;}
  const f=button.closest('form'),field=f.elements.namedItem(button.dataset.fieldCamera);
  const video=f.querySelector('video'),status=f.querySelector('[data-field-camera-status]');
  if (!field || !video || !f.isConnected) return;
  const label=button.textContent;
  button.dataset.scanning='1';button.textContent='Stop camera';
  await useCamera(id=>{
    if (!f.isConnected || !dialog.open) return;
    field.value=id;
    status.textContent='Last scan '+id;
    f.requestSubmit();
  },{video,continuous:button.hasAttribute('data-continuous'),onHint:message=>{
    if (status.textContent!==message) status.textContent=message;
  },onStop:()=>{
    delete button.dataset.scanning;button.textContent=label;
  }});
}
function imageLabelField() {
  return '<label class="field wide"><span>Read a label photo</span><input type="file" accept="image/png,image/jpeg,image/webp" data-label-photo></label>';
}
async function readLabelPhoto(file) {
  if (!file || file.size>12*1024*1024 || !['image/png','image/jpeg','image/webp'].includes(file.type))
    throw Error('Choose a PNG, JPEG or WebP label photo up to 12 MB.');
  let image;
  try {
    if (typeof createImageBitmap==='function') image=await createImageBitmap(file);
    else {
      const reader=new FileReader(), img=new Image();
      const data=await new Promise((resolve,reject)=>{reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(file);});
      img.src=data;await img.decode();image=img;
    }
    const decode = await makeLabelDecoder(1800,true);
    const code = await decode(image,image.width,image.height);
    if (!code) throw Error('No readable QR code in this photo. Try a close, well-lit image of one label.');
    return shelfCardId(code);
  } finally {image?.close?.();}
}
document.addEventListener('change',async event=>{
  const field=event.target;
  if (!field.matches('[data-label-photo]') || !field.files?.length) return;
  const generation=cameraGeneration;
  try {
    const code=await readLabelPhoto(field.files[0]);
    if (!field.isConnected || !dialog.open || generation!==cameraGeneration) return;
    if (field.closest('[data-till-camera]')) {
      dialog.close();await queueTillCode(code);
    } else await cardDetail(code);
  } catch(error) { if (field.isConnected) formError(dialog,error.message); }
  finally {field.value='';}
});
document.addEventListener('click',event=>{
  const field=event.target.closest?.('[data-field-camera]');
  if (field) {startLabelField(field);return;}
  if (!event.target.closest?.('[data-act="till-camera"]')) return;
  openDialog('Scan a checkout label','<div class="dialog-body" data-till-camera>' +
    (cameraAvailable()?'<button type="button" class="btn secondary" data-start-till-camera>Use camera</button><video playsinline muted hidden></video>':'')+
    imageLabelField()+'<div class="form-error" role="alert" hidden></div></div>');
  dialog.querySelector('[data-start-till-camera]')?.addEventListener('click',()=>useCamera(async code=>{
    dialog.close();await queueTillCode(code);
  }));
});
