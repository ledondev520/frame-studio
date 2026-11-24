try {
  var rawT = localStorage.getItem('frame-room:theme');
  var t = rawT ? JSON.parse(rawT) : (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
  if (t === 'light') {
    document.documentElement.dataset.theme = 'light';
    var m = document.querySelector('meta[name="theme-color"]');
    if (m) m.content = '#f4f5ef';
  }
  var rawL = localStorage.getItem('frame-room:lang');
  var l = rawL ? JSON.parse(rawL) : (/^zh\b/i.test(navigator.language || '') ? 'zh' : (navigator.language ? 'en' : 'zh'));
  if (l === 'en') document.documentElement.lang = 'en';
} catch (e) {}
