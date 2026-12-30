// Run in the page. Use stable IDs, never the gallery order or a rotating URL.
// Keep uploads separate from previous generations, even for a repeated prompt.
function galleryState() {
    const visible = s => [...document.querySelectorAll(s)].filter(el=>el.getClientRects().length);
    // A completed clip can stay mounted as a player with no thumbnail even
    // after hover ends. Only trust the source the player has actually decoded.
    function playbackKey(el) {
        const players=el.querySelectorAll('video');
        const v=players[0];
        if (players.length!==1 || !v.matches('video.fluid-media[aria-label="生成的视频"]:not([hidden])') ||
            !v.getClientRects().length || v.error || v.readyState<2 || !v.videoWidth || !v.videoHeight ||
            !el.querySelector('button[aria-label="下载"]') || !el.querySelector('button[aria-label="重复使用提示"]')) return null;
        const prefix=location.origin+'/asb/';
        if (!v.src?.startsWith(prefix) || v.currentSrc!==v.src || v.getAttribute('src')!==v.src) return null;
        const match=v.src.slice(prefix.length).match(/^([a-zA-Z0-9_-]{8,2048})=mm,\d+,\d+,\d+$/);
        // Use the same exclusion key as an /asb/ thumbnail with that token.
        return match ? 'thumb:'+match[1] : null;
    }
    const editors=visible('div.ProseMirror[role="textbox"]');
    const busy = 'flow-pending-tile,'+
        '[role=dialog],[role=alertdialog],input[type=password],button[aria-label*="停止生成"],'+
        'button[aria-label*="停止回答"],flow-stop-icon-button,'+
        'button[aria-label="停止"],flow-question-card,'+
        'flow-tile-error:not(flow-grid-tile-container[role="group"] flow-tile-error),'+
        'flow-error-tile:not(flow-grid-tile-container[role="group"] flow-error-tile)';
    // A failed render can keep its video wrapper. It is an error record,
    // never a player. Keep unknown, mixed and pending tiles subject to checks.
    const failedOnly = el => el.querySelector('flow-error-tile,flow-tile-error') &&
        el.closest('flow-grid-tile-container[role="group"]') && !el.querySelector('img,video,flow-pending-tile');
    const cards = [...document.querySelectorAll('flow-image-tile,flow-video-tile')].filter(el=>!failedOnly(el)).map(el=>{
        const video = el.matches('flow-video-tile');
        const img = el.querySelector(video?'img.thumbnail':'img[data-media-id]');
        let id = img?.getAttribute('data-media-id') || el.getAttribute('data-media-id') ||
            el.closest('[data-tile-id]')?.getAttribute('data-tile-id');
        if (!id && video && img?.src.startsWith(location.origin+'/asb/')) {
            id='thumb:'+new URL(img.src).pathname.slice(5).replace(/=s\d+(?:-rw)?$/, '');
        }
        const playerOnly=video && !img;
        const playback=playerOnly ? playbackKey(el) : null;
        if (!id && playback) id=playback;
        const generated=video || !!el.querySelector('button[aria-label="重复使用提示"]');
        const upload = generated ? '' : el.querySelector('button.footer-left[aria-label^="input-"]')?.getAttribute('aria-label') ||
            el.querySelector('.footer-title')?.textContent.trim() || '';
        const loaded=playerOnly ? !!playback : !!(img?.complete && img.naturalWidth);
        return {id,video,generated,upload,src:img?.src || '',loaded,playerOnly};
    });
    const empty = editors.length===1 && !editors[0].innerText.trim() &&
        !visible('flow-prompt-box .frame-trigger img,flow-prompt-box img[alt="素材图片"],flow-prompt-box button[aria-label="素材"] img,.ProseMirror [contenteditable=false]').length;
    const filters=visible('button.filter-segment[aria-pressed="true"]');
    const top=visible('cdk-virtual-scroll-viewport,.cdk-virtual-scrollable.page-container')
        .every(el=>el.scrollTop<=1);
    const all=filters.length===1 && (filters[0].getAttribute('aria-label') || filters[0].innerText).trim()==='所有媒体';
    const chat=location.pathname.includes('/chat/');
    const pendingTiles=visible('flow-pending-tile').length;
    const blocked=!!visible(busy).length;
    const loading=!blocked && ((!chat && !filters.length) ||
        !!visible('[role=progressbar],mat-spinner,mat-progress-bar,[aria-busy=true],[aria-label="正在加载预览"]').length);
    const adjust=chat || !empty || blocked || loading ? '' :
        !all ? (filters.length===1 && visible('button.filter-segment[aria-label="所有媒体"]').length===1?'filter':'') :
        !top ? 'scroll' : '';
    const srcs=s=>visible(s).map(i=>i.complete && i.naturalWidth?i.src:null);
    const text=editors.length===1 ? editors[0].innerText.replace(/\r\n/g,'\n') : null;
    // Chromium serializes adjacent ProseMirror paragraphs with two newlines.
    // Only reconstruct actual plain paragraphs. Never collapse typed blank lines.
    const blocks=text && editors[0].childNodes;
    let paragraphText;
    if (blocks?.length>1 && [...blocks].every(p=>p.tagName==='P' && !p.children.length)) {
        const parts=[...blocks].map(p=>p.textContent);
        if (parts.join('\n\n')===text) paragraphText=parts.join('\n');
    }
    const clear=visible('flow-prompt-box button[aria-label="清除提示"]');
    const clearable=editors.length===1 && clear.length===1 && !clear[0].disabled &&
        !!editors[0].closest('flow-prompt-box')?.contains(clear[0]) &&
        !visible('.ProseMirror [contenteditable=false]').length;
    return {cards, empty, text:text?.trim() ? text : '', paragraphText, origin:performance.timeOrigin, clearable,
        pendingTiles,blocked,all,top,assets:srcs('flow-prompt-box img[alt="素材图片"],flow-prompt-box button[aria-label="素材"] img'),
        frames:srcs('.frame-trigger img'), busy:blocked || loading || (!chat && (!all || !top)), adjust, loading,
        reason:blocked?'active':loading?'loading':(!chat && !all)?'filter':(!chat && !top)?'scroll':!empty?'editor':'',
        chip:visible('.direct-command-chip-label')[0]?.textContent.trim() || ''};
}

// These are observations, not evidence of a generation or authorization.
function pageCheck(view,history,names) {
    const {cards}=view;
    const present=cards.map(c=>c.id).filter(Boolean);
    return {reason:view.reason || '', cards:cards.length, pendingTiles:view.pendingTiles,
        missingIds:cards.length-present.length, duplicateIds:present.length-new Set(present).size,
        unloaded:cards.filter(c=>!c.loaded).length, players:cards.filter(c=>c.playerOnly).length,
        attachments:view.assets?.length,
        frames:view.frames?.length, top:view.top, all:view.all, history:history.length,
        uploads:cards.filter(c=>names.includes(c.upload)).length};
}

// Flow can renew several /asb/ preview URLs while inserting a single clip.
// Compare against the actual pre-click window, never the union of past windows.
// Only a one-place shift anchored by unchanged IDs can explain a renewal.
// This nominates a card for metadata inspection, not permission to deliver it.
function videoChange(view, baseline, known) {
    const {cards}=view;
    function check(ok,detail) {
        if (!ok) throw Object.assign(new Error('no-match'),{flowReason:'no-match',detail});
    }
    check(view.top && view.all && view.empty && !view.busy && !view.pendingTiles,'video-view');
    check(baseline?.length && cards.length<=baseline.length+1 &&
        new Set(baseline).size===baseline.length && baseline.every(id=>known.includes(id)) &&
        new Set(cards.map(c=>c.id)).size===cards.length,'video-window');
    const fresh=c=>c?.video && c.generated && c.loaded && !c.playerOnly && !known.includes(c.id);
    const head=cards[0], rivals=[];
    check(fresh(head),'video-head');
    let anchors=0, renewed=0, lastChange=0;
    for (let i=1;i<cards.length;i++) {
        const card=cards[i], old=baseline[i-1];
        if (card.id===old) {
            anchors++;
            continue;
        }
        // No missing, moved or replaced durable IDs. An uploaded reference
        // or an unseen row at the bottom cannot establish an insertion.
        check(old.startsWith('thumb:') && card.id.startsWith('thumb:') && fresh(card),'video-order');
        if (!anchors) rivals.push(card);
        lastChange=i;
        renewed++;
    }
    check(renewed && anchors>=2 && lastChange<cards.length-1,'video-anchors');
    return {item:head,rivals,renewed,anchors};
}

// A finished gallery entry describes one work, not the account. Compare
// the set (including repeated labels) only after clicking this request.
function renderSignal({tile,num,video,thumb,player,known,baseline,accountSelector,previousFailures,activityPrompt}) {
    const visible=s=>[...document.querySelectorAll(s)].filter(el=>el.getClientRects().length);
    const grid='flow-grid-tile-container[role="group"]';
    const failures=[], historical=new Set(), remaining=previousFailures?.slice();
    let issue=null, added=0, matching=0, refunded=false;
    const normal=s=>(s || '').trim().replace(/\s+/g,' ');
    for (const el of visible(grid)) {
        const text=(el.innerText || '').trim();
        const failed=/^warning\s+失败\s+/.test(text);
        if (!failed && !el.querySelector('flow-error-tile,flow-tile-error')) continue;
        if (el.querySelector('flow-pending-tile')) {
            issue ??= 'page-held';
            continue;
        }
        const id=el.getAttribute('data-tile-id') || el.getAttribute('aria-label')?.trim() || '';
        const restricted=/异常活动|操作频繁|限制使用|unusual activity|rate limit/i.test(text);
        const key=JSON.stringify([id,restricted]);
        failures.push(key);
        // Only the error component can attest to a refund. A prompt, a banner
        // or an unrelated restriction must never request a project change.
        const match=activityPrompt && normal(el.getAttribute('aria-label'))===normal(activityPrompt);
        if (match) {
            matching++;
            const error=el.querySelector('flow-video-tile flow-error-tile,flow-video-tile flow-tile-error');
            const notice=normal(error?.innerText);
            refunded=!!error?.getClientRects().length && !el.querySelector('img,video') &&
                (/^warning 失败 我们发现了一些异常活动/.test(notice) && notice.includes('我们将退还本次生成的费用') ||
                 /^warning failed .*unusual activity/i.test(notice) && /credits? will be refunded|we.ll refund/i.test(notice)) &&
                !/限制使用|验证身份|操作频繁|稍后重试|rate limit|suspended|verify|try again later/i.test(notice);
        }
        if (remaining) {
            const i=remaining.indexOf(key);
            if (i<0) {
                added++;
                if (restricted) issue='restricted';
                else issue ??= 'render-error';
                continue;
            }
            remaining.splice(i,1);
        }
        historical.add(el);
    }
    const alerts=visible('[role=alert], [role=alertdialog], [role=dialog], [role=status], mat-snack-bar-container, flow-banner, [role=banner]');
    const messages=alerts.filter(el=>!el.closest('[contenteditable=true],flow-expandable-prompt,.prompt-text'));
    const text=messages.map(el=>{
        const card=el.closest(grid);
        if (historical.has(card) && !el.closest('[role=dialog],[role=alertdialog],mat-snack-bar-container,flow-banner,[role=banner]')) {
            const failure=card.innerText.trim();
            if (failure.includes(el.innerText.trim())) return '';
            return el.innerText.replace(failure,'');
        }
        return el.innerText;
    }).join(' ');
    if (/异常活动|暂时无法|操作频繁|限制使用|点数不足|unusual activity|rate limit|try again later/i.test(text))
        issue='restricted';
    if (visible('iframe[src*="recaptcha"][title*="challenge"],input[type=password]').length ||
        messages.some(el=>/验证身份|重新登录|人机验证|verify you are human|sign in again/i.test(el.innerText))) issue='auth';
    if (accountSelector) {
        const accounts=[...document.querySelectorAll(accountSelector)].map(a=>a.getAttribute('aria-label') || '');
        const activity=matching===1 && refunded && (!remaining || (added===1 && !remaining.length));
        return {accounts,issue,failures,matching,activity,origin:performance.timeOrigin};
    }
    if (issue || /无法生成|生成失败|出了点问题[，,]\s*请重试/.test(text)) return 'notice';
    if (known) {
        // Virtual scrolling can expose an unseen old row while the new
        // request is still a placeholder. Keep the original render deadline.
        if (visible('flow-pending-tile').length) return false;
        const nodes = document.querySelectorAll(video ? thumb : 'flow-image-tile img[data-media-id]');
        for (const img of nodes) {
            let id = img.getAttribute('data-media-id') || img.closest('flow-video-tile')?.getAttribute('data-media-id') ||
                img.closest('[data-tile-id]')?.getAttribute('data-tile-id');
            if (!id && video && img.src?.startsWith(location.origin+'/asb/')) {
                id='thumb:'+new URL(img.src).pathname.slice(5).replace(/=s\d+(?:-rw)?$/, '');
            }
            if (!id || known.includes(id) || !img.complete || !img.naturalWidth) continue;
            if (video && baseline?.length && id.startsWith('thumb:')) {
                // A changed URL between unchanged neighbours can happen before
                // the progress tile even mounts. Don't consume the wait on it.
                // Use the same media positions as galleryState. New failures
                // have already returned 'notice' before this comparison.
                const tiles=[...document.querySelectorAll('flow-image-tile,flow-video-tile')].filter(el=>
                    !historical.has(el.closest(grid)) || el.querySelector('img,video,flow-pending-tile'));
                const index=tiles.indexOf(img.closest('flow-video-tile'));
                if (tiles.length<=baseline.length && baseline[index]?.startsWith('thumb:') &&
                    tiles.some((node,i)=>{
                        const stable=node.querySelector('img[data-media-id]')?.getAttribute('data-media-id');
                        return i>index && stable && stable===baseline[i];
                    })) continue;
            }
            return 'ready';
        }
    } else if (video) {
        if ([...document.querySelectorAll(thumb)].some(i => i.complete && i.naturalWidth) ||
            [...document.querySelectorAll(player)].some(v => v.readyState>=2 && v.videoWidth>0)) return 'ready';
    } else {
        const tiles = [...document.querySelectorAll(tile)];
        if (tiles.length>num && tiles.every(i => i.complete && i.naturalWidth)) return 'ready';
    }
    // The media tab shows a summary, not the error card in the chat view.
    // Inspect the icon and its reply in the same row without opening chat.
    const failed = el => !!el && /^出了点问题[，,]\s*请重试[。.]?$/.test(el.innerText.trim());
    for (const row of document.querySelectorAll('flow-agent-response-header .header-row')) {
        const icon = row.querySelector('mat-icon.error-icon');
        if (icon?.getClientRects().length && icon.textContent.trim() === 'report' &&
            failed(row.querySelector('.reply[aria-live="polite"] flow-markdown-content'))) return 'render-error';
    }
    const errors = document.querySelectorAll('.error-header flow-markdown-content.error-text');
    return [...errors].some(el => el.getClientRects().length && failed(el)) ? 'render-error' : false;
}

module.exports={galleryState,renderSignal,pageCheck,videoChange};
