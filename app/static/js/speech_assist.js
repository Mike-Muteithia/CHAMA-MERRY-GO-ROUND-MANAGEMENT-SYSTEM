(function () {
  const btn = document.getElementById("audio-summary-btn");
  if (!btn) return;

  let speaking = false;

  btn.addEventListener("click", function () {
    if (!("speechSynthesis" in window)) {
      alert("Audio narration is not supported in this browser.");
      return;
    }

    if (speaking) {
      window.speechSynthesis.cancel();
      speaking = false;
      btn.textContent = btn.dataset.labelListen;
      return;
    }

    const lang = btn.dataset.lang || "sw";
    const text = lang === "sw" ? btn.dataset.textSw : btn.dataset.textEn;

    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = lang === "sw" ? "sw-KE" : "en-KE";
    utterance.rate = 0.92; // Slightly slower for clear comprehension

    utterance.onstart = function () {
      speaking = true;
      btn.textContent = btn.dataset.labelStop;
    };
    utterance.onend = utterance.onerror = function () {
      speaking = false;
      btn.textContent = btn.dataset.labelListen;
    };

    window.speechSynthesis.speak(utterance);
  });
})();
