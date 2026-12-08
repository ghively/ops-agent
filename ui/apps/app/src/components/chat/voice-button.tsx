"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Icon } from "@/components/icons";

type Recognition = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  start: () => void;
  stop: () => void;
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null;
  onend: (() => void) | null;
  onerror: ((event: { error?: string }) => void) | null;
};

function recognitionClass(): (new () => Recognition) | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: new () => Recognition; webkitSpeechRecognition?: new () => Recognition };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

const noSubscribe = () => () => {};

/**
 * Tap, speak, and the question is sent. Uses the browser's own speech
 * recognition (Chrome, Edge, Safari); hidden where the browser has none.
 */
export function VoiceButton({ onText, disabled }: { onText: (text: string) => void; disabled?: boolean }) {
  // false on the server and during hydration, then the browser's real answer
  const supported = useSyncExternalStore(noSubscribe, () => recognitionClass() !== null, () => false);
  const [listening, setListening] = useState(false);
  const [heard, setHeard] = useState("");
  const [problem, setProblem] = useState("");
  const recognition = useRef<Recognition | null>(null);

  useEffect(() => () => recognition.current?.stop(), []);
  useEffect(() => {
    if (!problem) return;
    const timer = setTimeout(() => setProblem(""), 4000);
    return () => clearTimeout(timer);
  }, [problem]);

  if (!supported) return null;

  const toggle = () => {
    if (listening) {
      recognition.current?.stop();
      return;
    }
    const Speech = recognitionClass();
    if (!Speech) return;
    const r = new Speech();
    r.lang = navigator.language || "en-US";
    r.interimResults = true;
    r.continuous = false;
    let finalText = "";
    r.onresult = (event) => {
      let interim = "";
      for (let i = 0; i < event.results.length; i++) {
        const result = event.results[i];
        if (result.isFinal) finalText += result[0].transcript;
        else interim += result[0].transcript;
      }
      setHeard((finalText + interim).trim());
    };
    r.onerror = (event) => {
      setProblem(event.error === "not-allowed" ? "Microphone access is off for this site." : "Didn't catch that.");
    };
    r.onend = () => {
      setListening(false);
      setHeard("");
      const text = finalText.trim();
      if (text) onText(text);
    };
    recognition.current = r;
    setProblem("");
    setListening(true);
    r.start();
  };

  return (
    <>
      <button
        type="button"
        className={`chat-voice${listening ? " is-listening" : ""}`}
        onClick={toggle}
        disabled={disabled && !listening}
        aria-pressed={listening}
        aria-label={listening ? "Stop listening" : "Ask by voice"}
        title={listening ? "Stop listening" : "Ask by voice"}
      >
        <Icon name="mic" size={16} />
      </button>
      {(listening || problem) && (
        <p className="chat-voice-status" role="status" aria-live="polite">
          {problem || heard || "Listening…"}
        </p>
      )}
    </>
  );
}
