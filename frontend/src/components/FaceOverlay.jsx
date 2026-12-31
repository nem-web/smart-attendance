import React, { useState, useEffect } from "react";

export default function FaceOverlay({ faces, videoRef, mirrored = false }) {
  const [videoDimensions, setVideoDimensions] = useState(null);

  useEffect(() => {
    const video = videoRef.current?.video;
    if (!video) return;

    const measure = () => {
      const { videoWidth: width, videoHeight: height, clientWidth: displayWidth,
        clientHeight: displayHeight } = video;
      if (!width || !height || !displayWidth || !displayHeight) {
        setVideoDimensions(null);
        return;
      }

      setVideoDimensions(prev => {
        if (prev?.width === width && prev.height === height &&
            prev.displayWidth === displayWidth && prev.displayHeight === displayHeight) {
          return prev;
        }
        return { width, height, displayWidth, displayHeight };
      });
    };

    video.addEventListener("loadedmetadata", measure);
    video.addEventListener("resize", measure);
    const observer = new ResizeObserver(measure);
    observer.observe(video);
    measure();

    return () => {
      video.removeEventListener("loadedmetadata", measure);
      video.removeEventListener("resize", measure);
      observer.disconnect();
    };
  }, [videoRef]);

  const { width: videoWidth, height: videoHeight, displayWidth, displayHeight } = videoDimensions || {};

  if (!videoWidth) return null;

  // Assuming object-contain:
  // Calculate the actual rendered video size (letterboxed/pillarboxed)
  const videoAspect = videoWidth / videoHeight;
  const containerAspect = displayWidth / displayHeight;
  
  let renderWidth, renderHeight, offsetX, offsetY;

  if (containerAspect > videoAspect) {
     // Container is wider than video (black bars left/right)
     renderHeight = displayHeight;
     renderWidth = renderHeight * videoAspect;
     offsetY = 0;
     offsetX = (displayWidth - renderWidth) / 2;
  } else {
     // Container is taller than video (black bars top/bottom)
     renderWidth = displayWidth;
     renderHeight = displayWidth / videoAspect;
     offsetX = 0;
     offsetY = (displayHeight - renderHeight) / 2;
  }
  
  // Scale factors from Video Pixels -> Screen Pixels
  const scaleX = renderWidth / videoWidth;
  const scaleY = renderHeight / videoHeight;

  return (
    <div
      className="absolute inset-0 pointer-events-none"
      style={{ width: displayWidth, height: displayHeight }}
    >
      {faces.map((f, idx) => {
        const { top, right, bottom, left } = f.box;

        const boxWidth = (right - left) * scaleX;
        const boxHeight = (bottom - top) * scaleY;

        let x;
        if (mirrored) {
          x = offsetX + (videoWidth - right) * scaleX;
        } else {
          x = offsetX + left * scaleX;
        }

        const y = offsetY + top * scaleY;
        
        const color =
          f.status === "present"
            ? "var(--success)"
            : f.status === "uncertain"
            ? "var(--warning)"
            : f.status === "spoof"
            ? "var(--danger)" // Use danger color for spoof/fake
            : "var(--text-body)"; // Muted for unknown

        const label =
          f.status === "present"
            ? `${f.student?.name} (${Math.round(f.confidence * 100)}%)`
            : f.status === "uncertain"
            ? "Check ID"
            : f.status === "spoof"
            ? "FAKE/SPOOF"
            : "Unknown";

        return (
          <div
            key={idx}
            style={{
              position: "absolute",
              left: `${x}px`,
              top: `${y}px`,
              width: `${boxWidth}px`,
              height: `${boxHeight}px`,
              border: `2px solid ${color}`,
              borderRadius: "8px",
              background: `${color}20`,
              boxSizing: "border-box",
            }}
          >
            <div
              style={{
                position: "absolute",
                top: "-18px",
                left: 0,
                background: color,
                color: "var(--text-on-primary)",
                fontSize: "10px",
                padding: "2px 6px",
                borderRadius: "4px",
                whiteSpace: "nowrap",
                fontWeight: 600,
              }}
            >
              {label}
            </div>
          </div>
        );
      })}
    </div>
  );
}
