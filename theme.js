try {
  var rawT = localStorage.getItem('frame-room:theme');
  var t = rawT ? JSON.parse(rawT) : (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
  var isLight = t === 'light';
  var bg = isLight ? '#f4f5ef' : '#111311';
  if (isLight) document.documentElement.dataset.theme = 'light';
  else delete document.documentElement.dataset.theme;
  document.documentElement.style.backgroundColor = bg;
  document.documentElement.style.colorScheme = isLight ? 'light' : 'dark';
  var olds = document.querySelectorAll('meta[name="theme-color"]');
  for (var i = 0; i < olds.length; i++) olds[i].remove();
  var m = document.createElement('meta');
  m.name = 'theme-color';
  m.content = bg;
  document.head.appendChild(m);
  var rawL = localStorage.getItem('frame-room:lang');
  var l = rawL ? JSON.parse(rawL) : (/^zh\b/i.test(navigator.language || '') ? 'zh' : (navigator.language ? 'en' : 'zh'));
  if (l === 'en') document.documentElement.lang = 'en';
  var pth = location.pathname || '/';
  var isSub = /\/(?:admin|voice)(?:\/|\.html)?$/i.test(pth);
  if (!isSub && typeof fetch === 'function' && (!location.hash || location.hash.indexOf('activate=') < 0)) {
    var at = '';
    try {
      var rawAt = localStorage.getItem('frame-room:active-topic');
      if (rawAt) {
        at = rawAt.charAt(0) === '"' && rawAt.charAt(rawAt.length - 1) === '"' ? rawAt.slice(1, -1) : rawAt;
      } else {
        var stRaw = localStorage.getItem('frame-room:topics');
        if (stRaw) {
          var mt = /"activeId"\s*:\s*"([^"]+)"/.exec(stRaw);
          if (mt) at = mt[1];
        }
      }
    } catch (e2) {}
    var su = 'api/state?page_size=8' + (at ? '&active_topic=' + encodeURIComponent(at) : '');
    window.__h3EarlyState = {
      activeTopic: at,
      p: fetch(su, { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
        return r.ok ? r.json() : null;
      }).catch(function () { return null; })
    };
  }
} catch (e) {}
