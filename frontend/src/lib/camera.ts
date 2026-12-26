function validateJpegOptions(maxEdge: number, quality: number): void {
  if (!Number.isFinite(maxEdge) || maxEdge <= 0) {
    throw new RangeError("maxEdge must be a positive finite number.");
  }
  if (!Number.isFinite(quality) || quality <= 0 || quality > 1) {
    throw new RangeError("quality must be a finite number in (0, 1].");
  }
}

function fitWithinMaxEdge(width: number, height: number, maxEdge: number): { width: number; height: number } {
  if (Math.max(width, height) <= maxEdge) {
    return { width, height };
  }
  const scale = maxEdge / Math.max(width, height);
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  };
}

async function encodeToJpegBlob(
  source: CanvasImageSource,
  width: number,
  height: number,
  quality: number,
): Promise<Blob> {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  try {
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      throw new Error("Could not initialize image canvas.");
    }
    ctx.drawImage(source, 0, 0, width, height);
    return await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob(
        (b) => (b ? resolve(b) : reject(new Error("Could not encode JPEG photo."))),
        "image/jpeg",
        quality,
      );
    });
  } finally {
    canvas.width = 0;
    canvas.height = 0;
  }
}

export async function startCamera(video: HTMLVideoElement): Promise<() => void> {
  if (!video) {
    throw new Error("Video element is required.");
  }
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    throw new Error(
      "Camera requires a secure HTTPS site (or localhost on desktop). Open the secure site in a supported browser.",
    );
  }
  const stream = await navigator.mediaDevices.getUserMedia({
    video: { facingMode: { ideal: "environment" } },
    audio: false,
  });
  let stopped = false;
  const stop = () => {
    if (stopped) return;
    stopped = true;
    stream.getTracks().forEach((track) => track.stop());
    video.srcObject = null;
  };
  try {
    video.muted = true;
    video.playsInline = true;
    video.srcObject = stream;
    await video.play();
    return stop;
  } catch (error) {
    stop();
    throw error;
  }
}

export function describeCameraError(err: unknown): string {
  const e = err as { name?: string; message?: string };
  switch (e?.name) {
    case "NotAllowedError":
    case "PermissionDeniedError":
      return "Camera permission was denied. Allow camera access in your browser settings and tap Retry.";
    case "NotFoundError":
    case "DevicesNotFoundError":
      return "No camera device was found on this device.";
    case "NotReadableError":
    case "TrackStartError":
      return "The camera is busy in another app. Close other camera apps and tap Retry.";
    case "OverconstrainedError":
      return "Could not access the rear camera. Try again or use a supported browser.";
    default:
      return e?.message || "Could not start the camera. Check permissions and try again.";
  }
}

export async function captureFrameToJpegBlob(
  video: HTMLVideoElement,
  maxEdge = 1600,
  quality = 0.82,
): Promise<{ blob: Blob; width: number; height: number }> {
  validateJpegOptions(maxEdge, quality);
  if (!video) {
    throw new Error("Video element is required.");
  }
  const vw = video.videoWidth;
  const vh = video.videoHeight;
  if (!vw || !vh) {
    throw new Error("Camera preview is not ready yet. Wait a second and try again.");
  }
  const { width, height } = fitWithinMaxEdge(vw, vh, maxEdge);
  const blob = await encodeToJpegBlob(video, width, height, quality);
  return { blob, width, height };
}

export async function imageFileToJpegBlob(
  file: File,
  maxEdge = 1600,
  quality = 0.82,
): Promise<{ blob: Blob; width: number; height: number }> {
  validateJpegOptions(maxEdge, quality);
  if (!file || file.size <= 0) {
    throw new Error("Captured photo appears empty. Try taking it again.");
  }
  if (file.type && !file.type.toLowerCase().startsWith("image/")) {
    throw new Error("Only image files can be uploaded.");
  }
  const objectUrl = URL.createObjectURL(file);
  const img = new Image();
  try {
    await new Promise<void>((resolve, reject) => {
      img.onload = () => resolve();
      img.onerror = () => reject(new Error("Could not read the captured photo. Try taking it again."));
      img.src = objectUrl;
    });
    const rawWidth = img.naturalWidth || img.width;
    const rawHeight = img.naturalHeight || img.height;
    if (!rawWidth || !rawHeight) {
      throw new Error("Captured photo appears empty. Try taking it again.");
    }
    const { width, height } = fitWithinMaxEdge(rawWidth, rawHeight, maxEdge);
    const blob = await encodeToJpegBlob(img, width, height, quality);
    return { blob, width, height };
  } finally {
    img.onload = null;
    img.onerror = null;
    img.src = "";
    URL.revokeObjectURL(objectUrl);
  }
}
