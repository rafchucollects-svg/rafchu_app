import { useEffect, useRef, useState } from "react";
import { Camera } from "lucide-react";
import { Button } from "@/components/ui/button";

export function LiveCardCamera({ onCapture, onClose }) {
  const videoRef = useRef(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");
  const capturing = useRef(false);
  const active = useRef(false);

  useEffect(() => {
    let closed = false;
    let stream;
    active.current = true;
    const stop = () => stream?.getTracks().forEach((track) => track.stop());
    async function start() {
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: false,
          video: { facingMode: { ideal: "environment" }, width: { ideal: 1600 } },
        });
        if (closed) {
          stop();
          return;
        }
        videoRef.current.srcObject = stream;
        await videoRef.current.play();
      } catch {
        if (!closed) {
          stop();
          setError("Camera unavailable. You can take a photo with your phone or upload one.");
        }
      }
    }
    start();
    return () => {
      closed = true;
      active.current = false;
      stop();
    };
  }, []);

  function capture() {
    const video = videoRef.current;
    if (capturing.current || !video?.videoWidth || !video.videoHeight) return;
    capturing.current = true;
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 1800 / Math.max(video.videoWidth, video.videoHeight));
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    function fail() {
      capturing.current = false;
      setError("Could not capture this frame. Try another photo.");
    }
    try {
      canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
      canvas.toBlob(
        (blob) => {
          if (!active.current) return;
          if (!blob) {
            fail();
            return;
          }
          onCapture(blob);
        },
        "image/jpeg",
        0.9,
      );
    } catch {
      fail();
    }
  }

  return (
    <div className="space-y-2">
      <video
        ref={videoRef}
        autoPlay
        muted
        playsInline
        onLoadedData={() => setReady(true)}
        aria-label="Live card camera"
        className="w-full max-h-[45vh] rounded-lg bg-black object-contain"
      />
      {error && (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button onClick={capture} disabled={!ready}>
          <Camera className="h-4 w-4 mr-2" /> Scan now
        </Button>
        <Button onClick={onClose} variant="outline">
          Back to photos
        </Button>
      </div>
    </div>
  );
}
