/**
 * Plays the interviewer's voice, one clip at a time.
 *
 * One <audio> element is used for everything, because browsers allow sound per
 * element: once it has played inside a click, it may play again later by itself.
 */

// 50 ms of silence, played inside the first click to get that permission.
const SILENCE = "data:audio/wav;base64," + silentWav(400);
// A clip that makes no progress for this long is given up, so the queue goes on.
const STALL_MS = 6000;

export type PlayResult = "ended" | "stopped" | "failed" | "blocked";

let audio: HTMLAudioElement | null = null;
let unlocked = false;
let paused = false;
let finishCurrent: ((result: PlayResult) => void) | null = null;

function silentWav(samples: number): string {
  const bytes = new Uint8Array(44 + samples).fill(128);
  const view = new DataView(bytes.buffer);
  const text = (at: number, value: string) => [...value].forEach((c, i) => { bytes[at + i] = c.charCodeAt(0); });
  text(0, "RIFF"); view.setUint32(4, 36 + samples, true); text(8, "WAVEfmt ");
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, 8000, true); view.setUint32(28, 8000, true);
  view.setUint16(32, 1, true); view.setUint16(34, 8, true);
  text(36, "data"); view.setUint32(40, samples, true);
  return btoa(String.fromCharCode(...bytes));
}

function getAudio(): HTMLAudioElement {
  if (!audio) {
    audio = document.createElement("audio");
    audio.id = "global-ai-audio";
    audio.preload = "auto";
    audio.style.display = "none";
    document.body.appendChild(audio);
  }
  return audio;
}

/** Call this inside a click or touch. Resolves to true when sound is allowed. */
export async function unlockAudioContext(): Promise<boolean> {
  if (typeof window === "undefined") return false;
  if (unlocked || finishCurrent) return unlocked;
  const el = getAudio();
  el.src = SILENCE;
  try {
    await el.play();
    unlocked = true;
  } catch (e) {
    // AbortError means a real clip replaced the silence, which is fine.
    unlocked = (e as Error)?.name === "AbortError";
  }
  return unlocked;
}

export function isAudioUnlocked(): boolean {
  return unlocked;
}

export function pauseAudio(): void {
  paused = true;
  audio?.pause();
  if (typeof speechSynthesis !== "undefined") speechSynthesis.pause();
}

export function resumeAudio(): void {
  paused = false;
  if (typeof speechSynthesis !== "undefined") speechSynthesis.resume();
  if (audio && finishCurrent && audio.src.startsWith("blob:")) audio.play().catch(() => finishCurrent?.("failed"));
}

/** Stop the current clip. Its promise resolves to "stopped". */
export function stopCurrentAudio(): void {
  paused = false;
  finishCurrent?.("stopped");
}

/** Run one clip. Only its first result counts, so an old clip cannot end a new one. */
function run(start: (finish: (result: PlayResult) => void) => () => void): Promise<PlayResult> {
  finishCurrent?.("stopped");
  return new Promise((resolve) => {
    let cleanup: (() => void) | null = null;
    let done = false;
    const finish = (result: PlayResult) => {
      if (done) return;
      done = true;
      if (finishCurrent === finish) finishCurrent = null;
      cleanup?.();
      resolve(result);
    };
    finishCurrent = finish;
    cleanup = start(finish);
    if (done) cleanup();
  });
}

/** Play a base64 MP3 or WAV. "blocked" means the browser wants a click first. */
export function playMp3Base64(base64: string): Promise<PlayResult> {
  return run((finish) => {
    const el = getAudio();
    const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes], { type: base64.startsWith("UklGR") ? "audio/wav" : "audio/mpeg" }));

    let lastTime = -1;
    let lastProgress = Date.now();
    const watchdog = setInterval(() => {
      if (paused || el.currentTime !== lastTime) {
        lastTime = el.currentTime;
        lastProgress = Date.now();
      } else if (Date.now() - lastProgress > STALL_MS) {
        finish("failed");
      }
    }, 500);

    el.onended = () => finish("ended");
    el.onerror = () => finish("failed");
    el.src = url;
    el.volume = 1;
    if (!paused) {
      el.play().then(
        () => { unlocked = true; },
        (e) => {
          if (e?.name === "NotAllowedError") {
            unlocked = false;
            finish("blocked");
          } else if (e?.name !== "AbortError") {
            finish("failed");
          }
        }
      );
    }

    return () => {
      clearInterval(watchdog);
      el.onended = null;
      el.onerror = null;
      el.pause();
      URL.revokeObjectURL(url);
    };
  });
}

/** Read text with the browser's own voice, for when the server has no audio. */
export function speakText(text: string, language: string): Promise<PlayResult> {
  if (typeof speechSynthesis === "undefined") return Promise.resolve("failed");
  // Browsers silently drop speech that starts before the first click.
  if (!unlocked) return Promise.resolve("blocked");
  return run((finish) => {
    const utterance = new SpeechSynthesisUtterance(text);
    const base = language.startsWith("ar") ? "ar" : "en";
    const preferred = language === "ar-eg" ? "ar-EG" : base === "ar" ? "ar-SA" : "en-US";
    const voices = speechSynthesis.getVoices().filter((v) => v.lang.toLowerCase().startsWith(base));
    utterance.lang = preferred;
    utterance.voice = voices.find((v) => v.lang.replace("_", "-") === preferred) || voices[0] || null;
    utterance.onend = () => finish("ended");
    utterance.onerror = () => finish("failed");
    // Some browsers never report the end, for example when no voice is installed.
    const limit = setInterval(() => { if (!paused && !speechSynthesis.speaking) finish("failed"); }, 3000);
    speechSynthesis.cancel();
    speechSynthesis.speak(utterance);
    return () => {
      clearInterval(limit);
      utterance.onend = null;
      utterance.onerror = null;
      speechSynthesis.cancel();
    };
  });
}
