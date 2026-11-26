/* Startup diagnostics deliberately avoid newer JavaScript syntax. */
(function () {
  window.bfcReportError = function (text) {
    var box = document.getElementById('startup');
    box.hidden = false;
    box.className = 'message error';
    box.textContent = text + ' Run START_WORKBENCH.cmd, keep the terminal open, then reload the HTTP address shown there.';
    var ids = ['scan','stage','publish','rollback','upload'];
    for (var i=0;i<ids.length;i++) document.getElementById(ids[i]).disabled=true;
  };
  window.addEventListener('error', function(e) {
    window.bfcReportError('UI error: ' + (e.message || 'A required script could not load.'));
  });
  window.addEventListener('unhandledrejection', function(e) {
    window.bfcReportError('Operation failed: ' + String(e.reason));
  });
  window.addEventListener('load', function() {
    if (!window.bfcAppStarted) window.bfcReportError('The application script did not start.');
  });
})();
