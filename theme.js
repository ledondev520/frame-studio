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
} catch (e) {}
