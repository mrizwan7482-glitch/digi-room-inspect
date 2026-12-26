export async function startCamera(video: HTMLVideoElement): Promise<() => void> {
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    throw new Error(
      "Camera requires a secure HTTPS site (or localhost on desktop). Open the secure site in a supported browser.",
    );
  }
  const stream = await navigator.mediaDevices.getUserMedia({
    video: { facingMode: { ideal: "environment" } },
    audio: false,
  });
  const stop = () => {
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
  const vw = video.videoWidth;
  const vh = video.videoHeight;
  if (!vw || !vh) {
    throw new Error("Camera preview is not ready yet. Wait a second and try again.");
  }
  let width = vw;
  let height = vh;
  if (Math.max(width, height) > maxEdge) {
    const scale = maxEdge / Math.max(width, height);
    width = Math.round(width * scale);
    height = Math.round(height * scale);
  }
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    throw new Error("Could not initialize image canvas.");
  }
  ctx.drawImage(video, 0, 0, width, height);
  const blob = await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob(
      (b) => (b ? resolve(b) : reject(new Error("Could not encode JPEG photo."))),
      "image/jpeg",
      quality,
    );
  });
  return { blob, width, height };
}

export async function imageFileToJpegBlob(
  file: File,
  maxEdge = 1600,
  quality = 0.82,
): Promise<{ blob: Blob; width: number; height: number }> {
  const objectUrl = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("Could not read the captured photo. Try taking it again."));
      el.src = objectUrl;
    });
    let width = img.naturalWidth || img.width;
    let height = img.naturalHeight || img.height;
    if (!width || !height) {
      throw new Error("Captured photo appears empty. Try taking it again.");
    }
    if (Math.max(width, height) > maxEdge) {
      const scale = maxEdge / Math.max(width, height);
      width = Math.round(width * scale);
      height = Math.round(height * scale);
    }
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      throw new Error("Could not initialize image canvas.");
    }
    ctx.drawImage(img, 0, 0, width, height);
    const blob = await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob(
        (b) => (b ? resolve(b) : reject(new Error("Could not encode JPEG photo."))),
        "image/jpeg",
        quality,
      );
    });
    return { blob, width, height };
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}
