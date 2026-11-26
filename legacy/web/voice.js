/* Voice input never starts on page load and never submits a search automatically. */
(function (root) {
  'use strict';
  function attach({button, input, status, form, completionMessage = 'Готово. Проверьте название и нажмите «Найти».', environment = root}) {
    const Recognition = environment.SpeechRecognition || environment.webkitSpeechRecognition;
    const errors = {
      'not-allowed': 'Доступ к микрофону запрещён. Разрешите его в настройках сайта и попробуйте снова.',
      'service-not-allowed': 'Браузер не разрешает распознавание речи. Используйте голосовой ввод клавиатуры или другой браузер.',
      'audio-capture': 'Микрофон недоступен. Проверьте подключение и доступ к нему в системе.',
      'no-speech': 'Речь не услышана. Нажмите микрофон и попробуйте ещё раз.',
      'network': 'Сервис распознавания браузера недоступен. Проверьте интернет или используйте голосовой ввод клавиатуры.',
      'language-not-supported': 'Браузер не поддерживает распознавание русской речи.',
      'aborted': 'Голосовой ввод остановлен.'
    };
    let current = null;

    function reset(session, message) {
      if (current !== session) return;
      environment.clearTimeout(session.limit);
      environment.clearTimeout(session.watchdog);
      current = null;
      input.readOnly = false;
      button.textContent = '🎤 Голосом';
      button.setAttribute('aria-label', 'Ввести запрос голосом');
      button.setAttribute('aria-pressed', 'false');
      button.disabled = false;
      status.textContent = message;
    }

    function cancel() {
      if (!current) return;
      const session = current;
      reset(session, 'Голосовой ввод остановлен. Текст можно отредактировать.');
      try { session.recognition.abort(); } catch (_) { /* Already ended. */ }
    }

    function stop() {
      if (!current || current.stopping) return;
      const session = current;
      session.stopping = true;
      button.disabled = true;
      status.textContent = 'Завершаю распознавание…';
      session.watchdog = environment.setTimeout(cancel, 5000);
      try { session.recognition.stop(); } catch (_) { cancel(); }
    }

    function start() {
      let session;
      try {
        const recognition = new Recognition();
        session = {recognition, received: false, stopping: false, limit: null, watchdog: null};
        current = session;
        recognition.lang = 'ru-RU';
        recognition.continuous = true;
        recognition.interimResults = true;
        recognition.maxAlternatives = 1;
        input.readOnly = true;
        button.textContent = '⏹ Остановить';
        button.setAttribute('aria-label', 'Остановить голосовой ввод');
        button.setAttribute('aria-pressed', 'true');
        status.textContent = 'Подключаю микрофон. Если браузер спросит, разрешите доступ.';
        recognition.onstart = () => {
          if (current === session && !session.stopping) status.textContent = 'Слушаю… Произнесите название и нажмите «Остановить».';
        };
        recognition.onresult = event => {
          if (current !== session) return;
          // Results are cumulative: rebuild rather than appending duplicate interim words.
          const text = Array.from(event.results, result => result[0]?.transcript || '').join(' ').trim();
          if (text) {
            input.value = text;
            session.received = true;
          }
        };
        recognition.onerror = event => {
          if (current !== session) return;
          reset(session, errors[event.error] || 'Не удалось распознать речь. Попробуйте снова или введите запрос с клавиатуры.');
          try { recognition.abort(); } catch (_) { /* Already ended. */ }
        };
        recognition.onend = () => reset(session, session.received
          ? completionMessage
          : 'Речь не распознана. Предыдущий запрос сохранён; можно попробовать ещё раз.');
        session.limit = environment.setTimeout(stop, 60000);
        recognition.start();
      } catch (_) {
        if (session) {
          reset(session, 'Не удалось запустить микрофон. Попробуйте снова или используйте голосовой ввод клавиатуры.');
          try { session.recognition.abort(); } catch (_) { /* Not started. */ }
        } else {
          status.textContent = 'Распознавание речи недоступно в этом браузере. Используйте голосовой ввод клавиатуры.';
        }
      }
    }

    button.setAttribute('aria-pressed', 'false');
    if (!Recognition || environment.isSecureContext === false) {
      button.disabled = true;
      status.textContent = !Recognition
        ? 'В этом браузере голосовой ввод недоступен. Используйте диктовку клавиатуры (в Windows — Win+H) или другой браузер.'
        : 'Для микрофона откройте сайт по HTTPS или на localhost.';
      return {cancel};
    }
    button.addEventListener('click', () => current ? stop() : start());
    // Cancel before the form reads the query, so late recognition cannot change it.
    form.addEventListener('submit', cancel, true);
    input.addEventListener('keydown', event => { if (event.key === 'Escape') cancel(); });
    button.addEventListener('keydown', event => { if (event.key === 'Escape') cancel(); });
    environment.addEventListener('pagehide', cancel);
    environment.document.addEventListener('visibilitychange', () => {
      if (environment.document.hidden) cancel();
    });
    return {cancel};
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = {attach};
  else root.SearchFastVoice = {attach};
})(typeof window !== 'undefined' ? window : globalThis);
