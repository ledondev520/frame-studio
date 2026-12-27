'use strict';

// The page only observes production. Closing it never cancels a submitted run.
let productionTimer, productionSeq = 0, productionNext = 0;
let filmList = [], filmSignature = '', filmSubmitting = false;

function filmActive(f) {
  return f && (f.state === 'working' || f.state === 'joining');
}

function renderVisitor(info) {
  const panel = $('visitPanel');
  if (!panel) return;
  panel.hidden = !info || info.owner || role !== 'guest';
  if (panel.hidden) return;
  $('visitBudget').textContent = info.allowed
    ? L('今日可用 ' + info.remaining + ' 视频积分', info.remaining + ' video credits available today')
    : L('生成作品需要邀请码', 'An invitation is required to render');
  $('passForm').hidden = info.allowed;
  $('passInput').placeholder = L('输入邀请码', 'Invite code');
  $('passForm').querySelector('button').textContent = L('启用', 'Activate');
  $('passForm').onsubmit = async e => {
    e.preventDefault();
    try {
      const result = await api('visitor-access', {code: $('passInput').value.trim()});
      $('passInput').value = '';
      $('passMessage').textContent = L('已激活', 'Activated');
      renderVisitor(result);
    } catch (err) {
      $('passMessage').textContent = err.message;
    }
  };
}

async function filmAction(data) {
  if (filmSubmitting) return;
  filmSubmitting = true;
  try {
    const res = await api('films', data);
    await syncProduction(true);
    return res.film;
  } catch (e) {
    showJobsMsg(e.message, 6000);
    if (typeof sbState !== 'undefined' && sbState.open) {
      sbState.busyMsg = '';
      _renderStoryboardDrawer(true);
      if (typeof showFloatToast === 'function') showFloatToast(e.message, 5200);
    }
  } finally { filmSubmitting = false; }
}

async function requestFilm(dir, sb) {
  const live = filmList.find(f => f.board === sb.id && filmActive(f));
  if (live) {
    if (live.state === 'joining') {
      showJobsMsg(L('正在完成拼片，已无需重复提交。','Already finishing the film.'),3500);
      return;
    }
    if (live.state === 'working') await filmAction({action:'stop', id:live.id});
    return;
  }
  if (typeof _sbSaveChain !== 'undefined') await _sbSaveChain;
  if (dir.id !== sbState.dir?.id || sb.id !== sbState.sb?.id) return;
  const film = await filmAction({action:'start', board:sb.id, updated:sbState.sb.updated,
    refs:_sbRefIds().slice(0,7), bible:currentTopic()?.bible || null, quality:videoQuality, lang});
  if (film && typeof showFloatToast === 'function') {
    showFloatToast(filmActive(film) ? L('后台已接手，可关页后到作品库取片。','Rendering in the background. You may close this page.')
      : L('成片已在作品库。','Already in your library.'), 3800);
  }
}

async function refreshFilmBoard(board) {
  if (typeof sbState==='undefined' || !sbState.open || sbState.sb?.id!==board) return;
  const data = await api('storyboard/'+encodeURIComponent(sbState.dir.id));
  if (!sbState.open || sbState.sb?.id!==board || !data.storyboard) return;
  _ingestSbJobs(data);
  sbState.sb = data.storyboard;
  sbState.busyMsg = '';
  _renderStoryboardDrawer(true);
}

function filmButton(label, action) {
  const btn = tx('button',label,'ghostBtn compactBtn');
  btn.type='button';
  btn.onclick = async () => {
    btn.disabled = true;
    try { await action(); } catch (err) { showJobsMsg(err.message,5000); }
    finally { btn.disabled=false; }
  };
  return btn;
}

function renderFilms(list) {
  const shelf = $('filmShelf');
  const latest = list.filter((f,i) => list.findIndex(g=>g.board===f.board)===i);
  const previous = filmList;
  filmList = latest;
  if (typeof sbState!=='undefined' && sbState.open && sbState.sb && !sbState.loading) {
    const f = latest.find(r=>r.board===sbState.sb.id);
    const was = previous.find(r=>r.board===sbState.sb.id);
    if (filmActive(f)) {
      sbState.pipe = {id:f.id, active:true, joining:f.state==='joining', dirId:f.direction_id};
      sbState.busyMsg = f.message + ' · ' + f.finished + '/' + f.total + L(' 镜 · 可关页',' shots · safe to close');
      _renderStoryboardDrawer(false);
    } else if (sbState.pipe || (filmActive(was) && f)) {
      sbState.pipe = null;
      sbState.busyMsg = '';
      refreshFilmBoard(sbState.sb.id).catch(()=>_renderStoryboardDrawer(true));
    }
  }
  if (!shelf) return;
  const signature = JSON.stringify([lang,latest]);
  if (filmSignature===signature) return;
  filmSignature=signature;
  shelf.hidden=!latest.length;
  shelf.replaceChildren();
  for (const f of latest.slice(0, 6)) {
    const row = tx('article','','filmRun');
    const info = tx('div','','filmInfo');
    info.append(tx('strong',f.title), tx('span',f.message + ' · ' + f.finished + '/' + f.total + L(' 镜',' shots')));
    const progress = tx('progress','');
    progress.max=f.total;
    progress.value=f.finished;
    progress.setAttribute('aria-label',L('成片进度','Film progress'));
    info.append(progress);
    row.append(info);
    if (f.master) {
      row.append(filmButton(L('查看成片','Preview'), async ()=>{
        const r=await api('creation/'+f.master);
        rememberJobs([r.job]);
        openPreview(r.job,[r.job]);
      }));
      const a=tx('a',L('下载','Download'),'ghostBtn compactBtn');
      a.href='api/media/'+f.master+'?download=1';
      a.download='film.mp4';
      row.append(a);
    } else if (f.state==='working') {
      row.append(filmButton(L('暂停','Pause'),()=>filmAction({action:'stop', id:f.id})));
    } else if (f.state==='paused') {
      row.append(filmButton(L('核对分镜','Review'),async ()=>{
        const data=await api('storyboard/'+encodeURIComponent(f.direction_id));
        if (!data.storyboard || data.storyboard.id!==f.board) throw Error(L('分镜已更改','Storyboard changed'));
        const topic=topics.find(t=>t.id===data.storyboard.topic_id);
        if (!topic) throw Error(L('请从原项目的分镜表继续','Open the original project'));
        if (currentTopic().id!==topic.id) {
          syncActiveTopicFromDom();
          if (topic._stub) await hydrateTopic(topic);
          loadTopicIntoDom(topics.find(t=>t.id===topic.id));
        }
        const dir=currentTopic().directions?.find(d=>d.id===f.direction_id);
        if (!dir) throw Error(L('请从原项目的分镜表继续','Open the original project'));
        await openStoryboardDrawer(dir);
      }));
    }
    shelf.append(row);
  }
}

async function syncProduction(force=false) {
  if (typeof document==='undefined' || !$('filmShelf') || (!force && Date.now()<productionNext)) return;
  const seq=++productionSeq;
  clearTimeout(productionTimer);
  productionNext=Date.now()+4000;
  try {
    if (document.hidden && !force) return;
    const [list,access] = await Promise.all([
      api('films'), role==='guest' ? api('visitor-access') : Promise.resolve(null)
    ]);
    if (seq!==productionSeq) return;
    renderVisitor(access);
    renderFilms(list.films || []);
  } catch {
    // Keep the last state on a transient network error. This loop only reads.
  } finally {
    if (seq===productionSeq) productionTimer=setTimeout(()=>syncProduction(),filmList.some(filmActive)?4500:45000);
  }
}
