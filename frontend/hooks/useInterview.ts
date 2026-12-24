"use client";
import { useState, useRef, useEffect, useCallback } from "react";
import { useRouter } from "next/navigation";
import {
  playMp3Base64,
  speakText,
  stopCurrentAudio as stopAudio,
  pauseAudio as pauseAudioMgr,
  resumeAudio as resumeAudioMgr,
  unlockAudioContext,
} from "@/lib/audioManager";

// ─── Types ────────────────────────────────────────────────────────────────────
export interface Message {
  role: "ai" | "user" | "system";
  content: string;
  time: string;
  isWarning?: boolean;
}
export interface Telemetry {
  prompt: number;
  completion: number;
  latency: number;
  totalPrompt: number;
  totalCompletion: number;
  voiceTokens: number;
  totalVoiceTokens: number;
}
export interface LiveScores {
  technical: number;
  communication: number;
  problem_solving: number;
}
export interface SessionConfig {
  job_title: string;
  limit_mode: string;
  limit_value: number;
  voice_lang: string;
}

type VoiceLang = "en" | "ar" | "ar-eg";
interface VoiceClip { audio?: string; text?: string; language?: string }

const RECOGNITION_LANG: Record<VoiceLang, string> = { en: "en-US", ar: "ar-SA", "ar-eg": "ar-EG" };
// The server ignores answers that come faster than this.
const MIN_SEND_GAP_MS = 700;

export type TurnState = "LISTENING" | "THINKING" | "SPEAKING" | "EVALUATING" | "COMPLETED";

// ─── Hook ─────────────────────────────────────────────────────────────────────
export function useInterview(
  sessionId: string,
  isVoiceMuted: boolean,
  voiceLang: VoiceLang,
  onTranscriptChange: (t: string) => void
) {
  const router = useRouter();

  const [messages, setMessages] = useState<Message[]>([]);
  const [isConnected, setIsConnected] = useState(false);
  const [turnState, setTurnState] = useState<TurnState>("THINKING");
  const [isTyping, setIsTyping] = useState(false);
  const [isAiSpeaking, setIsAiSpeaking] = useState(false);
  const [isAudioPaused, setIsAudioPaused] = useState(false);
  const [isListening, setIsListening] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [questionCount, setQuestionCount] = useState(0);
  const [isWakingUpServer, setIsWakingUpServer] = useState(false);
  const [serverAwake, setServerAwake] = useState(true);
  const [liveScores, setLiveScores] = useState<LiveScores | null>(null);
  const [telemetry, setTelemetry] = useState<Telemetry>({
    prompt: 0, completion: 0, latency: 0, totalPrompt: 0, totalCompletion: 0, voiceTokens: 0, totalVoiceTokens: 0,
  });
  const [sessionConfig, setSessionConfig] = useState<SessionConfig | null>(null);
  // True when the browser refuses sound until the candidate clicks.
  const [audioBlocked, setAudioBlocked] = useState(false);
  // Words heard but not final yet. The candidate is still talking while this is set.
  const [interimText, setInterimText] = useState("");
  const [micError, setMicError] = useState<"denied" | "unavailable" | null>(null);

  const turnStateRef = useRef<TurnState>("THINKING");

  // Callers pass a new function on every render; the recognizer must not restart for that.
  const onTranscriptChangeRef = useRef(onTranscriptChange);
  useEffect(() => { onTranscriptChangeRef.current = onTranscriptChange; }, [onTranscriptChange]);

  const wsRef = useRef<WebSocket | null>(null);
  const recognitionRef = useRef<any>(null);
  const isListeningRef = useRef(false);
  const retryCount = useRef(0);
  const reconnectTimeoutRef = useRef<NodeJS.Timeout | null>(null);
  const isVoiceMutedRef = useRef(isVoiceMuted);
  const isAudioPausedRef = useRef(false);
  const audioQueue = useRef<VoiceClip[]>([]);
  const isPlayingAudio = useRef(false);
  // Every answer starts a turn. Voice and text from an older turn are dropped.
  const turnRef = useRef(0);
  const audioDoneRef = useRef(true);
  const lastSentRef = useRef(0);
  const lastAiTextRef = useRef("");
  const unansweredRef = useRef("");

  useEffect(() => { isVoiceMutedRef.current = isVoiceMuted; }, [isVoiceMuted]);

  const now = useCallback(
    () => new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
    []
  );

  useEffect(() => {
    if (!sessionId) return;
    const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
    fetch(`${API_URL}/api/session/${sessionId}/config`)
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => { if (data && !data.error) setSessionConfig(data); })
      .catch(() => {});
  }, [sessionId]);

  const setTurn = useCallback((next: TurnState) => {
    // Kept in the ref as well, because socket events can arrive before a render.
    turnStateRef.current = next;
    setTurnState(next);
  }, []);

  const stopListening = useCallback(() => {
    isListeningRef.current = false;
    setInterimText("");
    recognitionRef.current?.stop();
  }, []);

  /** The voice has nothing left to play, so it is the candidate's turn. */
  const settleAfterVoice = useCallback(() => {
    if (isPlayingAudio.current || audioQueue.current.length > 0) return;
    setIsAiSpeaking(false);
    if (audioDoneRef.current && turnStateRef.current === "SPEAKING") setTurn("LISTENING");
  }, [setTurn]);

  const processAudioQueue = useCallback(async () => {
    if (isPlayingAudio.current || isAudioPausedRef.current) return;
    isPlayingAudio.current = true;
    while (audioQueue.current.length > 0 && !isAudioPausedRef.current) {
      const clip = audioQueue.current[0];
      // The microphone would hear the interviewer and send that as an answer.
      stopListening();
      setIsAiSpeaking(true);
      const result = clip.audio
        ? await playMp3Base64(clip.audio)
        : await speakText(clip.text || "", clip.language || "en");
      if (result === "blocked") {
        // Keep the clip. It plays after the next click.
        setAudioBlocked(true);
        break;
      }
      setAudioBlocked(false);
      // Stopping empties the queue, so remove only the clip that just played.
      if (audioQueue.current[0] === clip) audioQueue.current.shift();
    }
    isPlayingAudio.current = false;
    settleAfterVoice();
  }, [settleAfterVoice, stopListening]);

  const queueClip = useCallback((clip: VoiceClip) => {
    if (isVoiceMutedRef.current) return;
    audioQueue.current.push(clip);
    processAudioQueue();
  }, [processAudioQueue]);

  const playAudio = useCallback((audio: string) => queueClip({ audio }), [queueClip]);

  // Sound needs a click first. Any click on the page will do, at any time.
  useEffect(() => {
    const handleInteraction = async () => {
      if (await unlockAudioContext()) processAudioQueue();
    };
    window.addEventListener("click", handleInteraction);
    window.addEventListener("touchend", handleInteraction);
    return () => {
      window.removeEventListener("click", handleInteraction);
      window.removeEventListener("touchend", handleInteraction);
    };
  }, [processAudioQueue]);

  const pauseAudio = useCallback(() => {
    pauseAudioMgr();
    isAudioPausedRef.current = true;
    setIsAudioPaused(true);
  }, []);

  const resumeAudio = useCallback(() => {
    isAudioPausedRef.current = false;
    setIsAudioPaused(false);
    resumeAudioMgr();
    processAudioQueue();
  }, [processAudioQueue]);

  const clearVoice = useCallback(() => {
    audioQueue.current = [];
    audioDoneRef.current = true;
    isAudioPausedRef.current = false;
    setIsAudioPaused(false);
    setAudioBlocked(false);
    setIsAiSpeaking(false);
    stopAudio();
  }, []);

  /** Stop the voice, and tell the server not to send the rest of it. */
  const stopCurrentAudio = useCallback(() => {
    const wasSpeaking = turnStateRef.current === "SPEAKING";
    clearVoice();
    if (!wasSpeaking) return;
    turnRef.current += 1;
    setTurn("LISTENING");
    if (wsRef.current?.readyState === WebSocket.OPEN) wsRef.current.send(JSON.stringify({ type: "interrupt" }));
  }, [clearVoice, setTurn]);

  // Speech Recognition
  useEffect(() => {
    if (typeof window === "undefined") return;
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SR) return;
    const r = new SR();
    r.continuous = true;
    r.interimResults = true;
    r.lang = RECOGNITION_LANG[voiceLang];
    r.onstart = () => { setIsListening(true); setMicError(null); };
    r.onresult = (e: any) => {
      // Words from while the interviewer talks or thinks are not an answer.
      if (!isListeningRef.current || isPlayingAudio.current || turnStateRef.current === "THINKING") return;

      let transcript = "";
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; ++i) {
        if (e.results[i].isFinal) transcript += e.results[i][0].transcript + " ";
        else interim += e.results[i][0].transcript;
      }
      setInterimText(interim);
      if (transcript) onTranscriptChangeRef.current(transcript);
    };
    r.onerror = (e: any) => {
      // "no-speech" and "aborted" are normal, and onend starts the microphone again.
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        isListeningRef.current = false;
        setMicError("denied");
      } else if (e.error === "audio-capture" || e.error === "network" || e.error === "language-not-supported") {
        isListeningRef.current = false;
        setMicError("unavailable");
      }
    };
    r.onend = () => {
      setInterimText("");
      if (!isListeningRef.current) { setIsListening(false); return; }
      setTimeout(() => {
        if (!isListeningRef.current || recognitionRef.current !== r) return;
        try { r.start(); } catch {}
      }, 200);
    };
    recognitionRef.current = r;
    return () => {
      // Without this, onend restarts the old recognizer after it is replaced.
      r.onend = null;
      isListeningRef.current = false;
      setIsListening(false);
      try { r.stop(); } catch {}
    };
  }, [voiceLang]);

  const toggleListening = useCallback(() => {
    if (isListeningRef.current) { stopListening(); return; }
    if (!recognitionRef.current) { setMicError("unavailable"); return; }
    // Pressing the microphone means the candidate wants to talk now.
    stopCurrentAudio();
    isListeningRef.current = true;
    // If the last session is still closing, start() throws and onend starts it again.
    try { recognitionRef.current.start(); } catch {}
  }, [stopCurrentAudio, stopListening]);

  const connectWebSocket = useCallback(() => {
    if (wsRef.current?.readyState === WebSocket.OPEN) return;
    const WS_URL = process.env.NEXT_PUBLIC_WS_URL || "ws://localhost:8000";
    const ws = new WebSocket(`${WS_URL}/ws/${sessionId}?turn=${turnRef.current}`);
    wsRef.current = ws;

    ws.onopen = () => { setIsConnected(true); retryCount.current = 0; };

    ws.onmessage = (event) => {
      try {
        const d = JSON.parse(event.data);

        // Events without a turn (warnings, telemetry) are always wanted.
        if (d.turn_id !== undefined && d.turn_id !== turnRef.current) return;

        if (d.type === "text_delta") {
          setIsTyping(false);
          setStreamingText((prev) => prev + d.delta);

        } else if (d.type === "message") {
          if (d.question_count !== undefined) setQuestionCount(d.question_count);
          // After a reconnect the server repeats the last question. Skip it if it is already here.
          if (d.replay && d.content === lastAiTextRef.current) {
            // The answer was sent on a connection that had already died, so send it again.
            if (!d.awaiting_reply && turnStateRef.current === "THINKING" && unansweredRef.current) {
              ws.send(JSON.stringify({ type: "message", content: unansweredRef.current, turn_id: turnRef.current }));
            }
            return;
          }
          setMessages((prev) => [
            ...prev,
            { role: d.is_warning ? "system" : "ai", content: d.content, time: now(), isWarning: d.is_warning },
          ]);
          if (d.is_warning) return;

          setIsTyping(false);
          setStreamingText("");
          lastAiTextRef.current = d.content;
          unansweredRef.current = "";
          if (d.awaiting_reply) return;
          audioDoneRef.current = false;
          setTurn("SPEAKING");
          if (d.replay) ws.send(JSON.stringify({ type: "repeat_audio", turn_id: turnRef.current }));

          if (d.interview_over) {
            clearVoice();
            stopListening();
            setTurn("EVALUATING");
            // Smooth auto-redirect to scorecard page
            setTimeout(() => {
              router.push(`/scorecard/${sessionId}`);
            }, 2500);
          }

        } else if (d.type === "audio_chunk") {
          if (d.audio_base64) queueClip({ audio: d.audio_base64 });
        } else if (d.type === "audio_text") {
          queueClip({ text: d.text, language: d.language });
        } else if (d.type === "audio_end") {
          audioDoneRef.current = true;
          settleAfterVoice();
        } else if (d.type === "telemetry") {
          setTelemetry((prev) => ({
            prompt: d.prompt_tokens ?? 0,
            completion: d.completion_tokens ?? 0,
            latency: d.latency_ms ?? 0,
            totalPrompt: prev.totalPrompt + (d.prompt_tokens ?? 0),
            totalCompletion: prev.totalCompletion + (d.completion_tokens ?? 0),
            voiceTokens: d.voice_tokens ?? 0,
            totalVoiceTokens: prev.totalVoiceTokens + (d.voice_tokens ?? 0),
          }));

        } else if (d.type === "live_scores") {
          setLiveScores(d.scores);

        } else if (d.type === "evaluation_complete") {
          setTurn("COMPLETED");
          router.push(`/scorecard/${sessionId}`);

        } else if (d.type === "error") {
          setIsTyping(false);
          setStreamingText("");
          setTurn("LISTENING");
          setMessages((prev) => [...prev, { role: "system", content: d.message, time: now(), isWarning: true }]);
          console.error("[WS] Server error:", d.message);
        }
      } catch (e) {
        console.error("[WS] Message parse error:", e);
      }
    };

    ws.onclose = () => {
      setIsConnected(false);
      // No more voice is coming on this connection.
      audioDoneRef.current = true;
      settleAfterVoice();
      if (turnStateRef.current === "EVALUATING" || turnStateRef.current === "COMPLETED") return;
      const delay = Math.min(1000 * 2 ** retryCount.current, 30000);
      reconnectTimeoutRef.current = setTimeout(() => {
        retryCount.current += 1;
        connectWebSocket();
      }, delay);
    };

    ws.onerror = (e) => {
      console.error("[WS] Error:", e);
    };
  }, [sessionId, now, queueClip, router, clearVoice, settleAfterVoice, setTurn, stopListening]);

  // Intelligent wake-up indicator: only display if initial connection takes > 4s
  useEffect(() => {
    if (isConnected) {
      setIsWakingUpServer(false);
      return;
    }
    const timer = setTimeout(() => {
      if (!isConnected) setIsWakingUpServer(true);
    }, 4000);
    return () => clearTimeout(timer);
  }, [isConnected]);

  // Tab-switch integrity monitoring (Anti-Cheat Proctoring)
  const lastTabSwitchSent = useRef<number>(0);
  useEffect(() => {
    if (typeof document === "undefined") return;

    const handleVisibilityChange = () => {
      if (document.hidden && wsRef.current?.readyState === WebSocket.OPEN) {
        const nowMs = Date.now();
        // Throttle tab switch alerts by at least 4 seconds to prevent flood
        if (nowMs - lastTabSwitchSent.current > 4000) {
          lastTabSwitchSent.current = nowMs;
          console.warn("[Anti-Cheat] Tab switch captured. Sending telemetry signal...");
          wsRef.current.send(JSON.stringify({ type: "tab_switch" }));
        }
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("blur", handleVisibilityChange);

    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("blur", handleVisibilityChange);
    };
  }, []);

  useEffect(() => {
    if (sessionId) connectWebSocket();
    return () => {
      if (wsRef.current) {
        // Leaving the page is not a dropped connection, so do not reconnect.
        wsRef.current.onclose = null;
        wsRef.current.close();
        wsRef.current = null;
      }
      if (reconnectTimeoutRef.current) clearTimeout(reconnectTimeoutRef.current);
      audioQueue.current = [];
      stopAudio();
    };
  }, [sessionId, connectWebSocket]);

  /** Returns false if the answer was not sent, so the page can keep it. */
  const sendMessage = useCallback(
    (content: string): boolean => {
      if (!content.trim() || wsRef.current?.readyState !== WebSocket.OPEN) return false;
      if (turnStateRef.current === "EVALUATING" || turnStateRef.current === "COMPLETED") return false;
      if (Date.now() - lastSentRef.current < MIN_SEND_GAP_MS) return false;
      lastSentRef.current = Date.now();

      turnRef.current += 1;
      unansweredRef.current = content;
      clearVoice();
      setTurn("THINKING");
      setMessages((prev) => [...prev, { role: "user", content, time: now() }]);
      setIsTyping(true);
      setStreamingText("");
      wsRef.current.send(JSON.stringify({ type: "message", content, turn_id: turnRef.current }));
      return true;
    },
    [now, clearVoice, setTurn]
  );

  const sendEndInterview = useCallback(() => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      turnRef.current += 1;
      clearVoice();
      stopListening();
      setTurn("EVALUATING");
      wsRef.current.send(JSON.stringify({ type: "end_interview", turn_id: turnRef.current }));
      setIsTyping(true);
      // Failsafe auto-redirect after 3.5 seconds
      setTimeout(() => {
        router.push(`/scorecard/${sessionId}`);
      }, 3500);
    }
  }, [router, sessionId, clearVoice, stopListening, setTurn]);

  const changeLanguage = useCallback((lang: VoiceLang) => {
    if (wsRef.current?.readyState !== WebSocket.OPEN) return;
    turnRef.current += 1;
    clearVoice();
    setTurn("THINKING");
    setIsTyping(true);
    setStreamingText("");
    wsRef.current.send(JSON.stringify({ type: "change_language", content: lang, turn_id: turnRef.current }));
  }, [clearVoice, setTurn]);

  /** Hear the last question again. */
  const repeatQuestion = useCallback(() => {
    if (wsRef.current?.readyState !== WebSocket.OPEN || turnStateRef.current !== "LISTENING") return;
    turnRef.current += 1;
    clearVoice();
    stopListening();
    audioDoneRef.current = false;
    setTurn("SPEAKING");
    wsRef.current.send(JSON.stringify({ type: "repeat_audio", turn_id: turnRef.current }));
  }, [clearVoice, stopListening, setTurn]);

  return {
    messages, isConnected, isTyping, turnState, isAiSpeaking, isListening, isWakingUpServer,
    questionCount, liveScores, telemetry, streamingText, sessionConfig, audioBlocked, interimText, micError,
    sendMessage, sendEndInterview, changeLanguage, repeatQuestion, playAudio, processAudioQueue,
    toggleListening, stopListening, stopCurrentAudio, isAudioPaused, pauseAudio, resumeAudio,
  };
}
