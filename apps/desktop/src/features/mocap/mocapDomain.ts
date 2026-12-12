/**
 * Display rules for motion capture, ported from the retired AniMocap Studio
 * (gui_main.cpp, kept at tag archive-2026-10-23) so results read the same as
 * before. No motion maths lives here: every edit goes through the engine.
 */
import type { PoseData, PoseDelta, Take, TakeView } from "./mocapApi";

export const JOINT_LABELS: Record<string, string> = {
  sceneRoot: "root",
  hips: "hips",
  spine: "spine",
  chest: "chest",
  upperChest: "upper chest",
  neck: "neck",
  head: "head",
  leftShoulder: "left clavicle",
  leftUpperArm: "left shoulder",
  leftLowerArm: "left elbow",
  leftHand: "left wrist",
  rightShoulder: "right clavicle",
  rightUpperArm: "right shoulder",
  rightLowerArm: "right elbow",
  rightHand: "right wrist",
  leftUpperLeg: "left hip",
  leftLowerLeg: "left knee",
  leftFoot: "left ankle",
  leftToes: "left toes",
  rightUpperLeg: "right hip",
  rightLowerLeg: "right knee",
  rightFoot: "right ankle",
  rightToes: "right toes"
};

export function jointLabel(semantic: string) {
  return JOINT_LABELS[semantic] ?? semantic;
}

export type BoneSide = "center" | "left" | "right";

export function boneSide(semantic: string): BoneSide {
  if (semantic.startsWith("left")) return "left";
  if (semantic.startsWith("right")) return "right";
  return "center";
}

/** Capture stage codes from backend/mocap/progress.py. */
export const STAGE_LABELS: Record<string, string> = {
  loading_models: "Loading models",
  pose: "Tracking pose (HRNet + optical flow)",
  visual_recovery_starting: "Starting visual correction",
  visual_recovery: "Visual correction",
  visual_recovery_finishing: "Collecting visual corrections",
  pose_per_view: "Tracking joints per view",
  visual_recovery_per_view: "Visual correction per view",
  multiview_solve: "Aligning and solving views",
  triangulation: "Triangulating",
  kinematic_reconstruction: "Kinematic reconstruction",
  refining: "Refining skeleton",
  building: "Building motion",
  finishing: "Finishing motion data",
  failing: "Collecting failure details"
};

const STATUS_LABELS: Record<string, string> = {
  new: "Not captured",
  capturing: "Capturing",
  cancelling: "Cancelling",
  ready: "Ready",
  failed: "Failed",
  cancelled: "Cancelled",
  interrupted: "Interrupted"
};

export function statusLabel(take: Take) {
  return STATUS_LABELS[take.capture.status] ?? take.capture.status;
}

export const ISSUE_REASONS: Record<string, string> = {
  left_right_swap: "Left/right swap",
  missing_joints: "Missing joints",
  gpu_npu_disagreement: "GPU/NPU disagreement"
};

/** Studio ``format_elapsed``. */
export function formatDuration(seconds: number | null | undefined) {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 1) return "estimating";
  const rounded = Math.round(seconds);
  if (rounded < 60) return `${rounded} s`;
  const minutes = Math.floor(rounded / 60);
  if (minutes < 60) return `${minutes} min ${rounded % 60} s`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/**
 * Pose frame shown at a source time: the nearest frame by ``time_s`` (Studio
 * ``pose_frame``). Frames come from the engine's timestamps, never from
 * ``currentTime * fps``, so variable frame rates and offsets stay aligned.
 */
export function frameAtTime(times: readonly number[], time: number) {
  if (!times.length) return 0;
  let low = 0;
  let high = times.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (times[middle] < time) low = middle + 1;
    else high = middle;
  }
  if (low >= times.length) return times.length - 1;
  if (low === 0) return 0;
  return Math.abs(times[low - 1] - time) < Math.abs(times[low] - time) ? low - 1 : low;
}

export type Vec3 = [number, number, number];

export function jointCount(pose: PoseData) {
  return pose.joints.length;
}

export function imagePoint(pose: PoseData, frame: number, joint: number): [number, number] {
  const k = (frame * pose.joints.length + joint) * 2;
  return [pose.image[k], pose.image[k + 1]];
}

export function worldPoint(pose: PoseData, frame: number, joint: number): Vec3 {
  const k = (frame * pose.joints.length + joint) * 3;
  return [pose.position[k], pose.position[k + 1], pose.position[k + 2]];
}

export function sample(pose: PoseData, frame: number, joint: number) {
  const k = frame * pose.joints.length + joint;
  return { confidence: pose.confidence[k], valid: pose.valid[k] === 1 };
}

export function framePositions(pose: PoseData, frame: number): Vec3[] {
  return pose.joints.map((_, joint) => worldPoint(pose, frame, joint));
}

export type Projection = {
  project: (point: Vec3) => [number, number];
  depth: (point: Vec3) => number;
  floorY: number;
  scale: number;
};

/** Studio ``make_motion_projection``: orbit by yaw/pitch, fit to the viewport, feet on the floor line. */
export function makeProjection(
  yawDegrees: number,
  pitchDegrees: number,
  viewport: { width: number; height: number },
  positions: readonly Vec3[],
  comparison: readonly Vec3[] = [],
  padding = 22
): Projection {
  const yaw = (yawDegrees * Math.PI) / 180;
  const pitch = (pitchDegrees * Math.PI) / 180;
  const cy = Math.cos(yaw);
  const sy = Math.sin(yaw);
  const cp = Math.cos(pitch);
  const sp = Math.sin(pitch);
  const raw = ([x, y, z]: Vec3): [number, number] => {
    const rx = cy * x + sy * z;
    const rz = -sy * x + cy * z;
    return [rx, cp * y - sp * rz];
  };
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (const point of [...positions, ...comparison]) {
    const [px, py] = raw(point);
    if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
    minX = Math.min(minX, px);
    maxX = Math.max(maxX, px);
    minY = Math.min(minY, py);
    maxY = Math.max(maxY, py);
  }
  if (!Number.isFinite(minX) || !Number.isFinite(minY)) {
    [minX, maxX, minY, maxY] = [-1, 1, 0, 1];
  }
  const width = Math.max(0.1, maxX - minX);
  const height = Math.max(0.1, maxY - minY);
  const scale = Math.min(
    Math.max(24, viewport.width - padding * 2) / width,
    Math.max(24, viewport.height - padding * 2) / height
  );
  const originX = viewport.width / 2 - ((minX + maxX) / 2) * scale;
  const floorY = viewport.height - padding;
  const originY = floorY + minY * scale;
  return {
    project: (point) => {
      const [px, py] = raw(point);
      return [originX + px * scale, originY - py * scale];
    },
    depth: ([x, y, z]) => sp * y + cp * (-sy * x + cy * z),
    floorY,
    scale
  };
}

/**
 * Frames where a valid observed joint is below the Studio low-confidence line
 * (0.35). Inferred samples have confidence 0 by contract and are listed apart.
 */
export function lowConfidenceFrames(pose: PoseData, threshold = 0.35) {
  const joints = pose.joints.length;
  const inferred = inferredSet(pose);
  const frames: number[] = [];
  for (let frame = 0; frame < pose.times.length; frame++) {
    for (let joint = 0; joint < joints; joint++) {
      const k = frame * joints + joint;
      if (pose.valid[k] === 1 && pose.confidence[k] < threshold && !inferred.has(k)) {
        frames.push(frame);
        break;
      }
    }
  }
  return frames;
}

/** Group consecutive frame numbers into inclusive ranges for a compact list. */
export function frameRuns(frames: readonly number[]): [number, number][] {
  const runs: [number, number][] = [];
  for (const frame of frames) {
    const last = runs[runs.length - 1];
    if (last && frame === last[1] + 1) last[1] = frame;
    else runs.push([frame, frame]);
  }
  return runs;
}

export function inferredSet(pose: PoseData) {
  return new Set(pose.inferred.map(([frame, joint]) => frame * pose.joints.length + joint));
}

/** Millimetre distance between two poses at one joint, for the A/B depth readout. */
export function distanceMm(a: Vec3, b: Vec3) {
  return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) * 1000;
}

/** A pose with the engine's changed frames written in (returns a new object). */
export function applyDelta(pose: PoseData, delta: PoseDelta, inferred?: [number, number][]): PoseData {
  const next: PoseData = {
    ...pose,
    image: pose.image.slice(),
    position: pose.position.slice(),
    confidence: pose.confidence.slice(),
    valid: pose.valid.slice(),
    inferred: inferred ?? pose.inferred
  };
  const joints = pose.joints.length;
  delta.frames.forEach((frame, index) => {
    for (const [key, width] of [
      ["image", 2],
      ["position", 3],
      ["confidence", 1],
      ["valid", 1]
    ] as const) {
      const size = joints * width;
      const source = delta[key];
      const target = next[key];
      for (let k = 0; k < size; k++) target[frame * size + k] = source[index * size + k];
    }
  });
  return next;
}

/**
 * Multiview review on the reference timeline (Studio review_source_time): the
 * view's fractional frame at a reference frame, and the time to seek its video to.
 */
export function viewFrameAt(view: TakeView, referenceFrame: number) {
  const map = view.sourceFrameAtReference;
  const count = view.pose.times.length;
  if (!count) return 0;
  if (!map.length) return Math.min(Math.max(referenceFrame, 0), count - 1);
  const value = map[Math.min(Math.max(referenceFrame, 0), map.length - 1)];
  return Math.min(Math.max(value, 0), count - 1);
}

export function viewTimeAt(view: TakeView, referenceFrame: number) {
  const times = view.pose.times;
  if (!times.length) return 0;
  const source = viewFrameAt(view, referenceFrame);
  const before = Math.floor(source);
  const after = Math.min(before + 1, times.length - 1);
  return times[before] + (times[after] - times[before]) * (source - before);
}

/** The reference frame whose mapped view frame is nearest to the view's frame at ``seconds``. */
export function referenceFrameForViewTime(view: TakeView, seconds: number, referenceCount: number) {
  const target = frameAtTime(view.pose.times, seconds);
  const map = view.sourceFrameAtReference;
  if (!map.length) return Math.min(Math.max(target, 0), Math.max(referenceCount - 1, 0));
  let best = 0;
  let bestDistance = Infinity;
  for (let frame = 0; frame < map.length; frame++) {
    const distance = Math.abs(map[frame] - target);
    if (distance < bestDistance) {
      best = frame;
      bestDistance = distance;
    }
  }
  return best;
}

/** Stop once per flagged frame even if several review marks point to it. */
export function reviewFrames(frameCount: number, ...groups: readonly number[][]) {
  return [...new Set(groups.flat())]
    .filter((frame) => Number.isInteger(frame) && frame >= 0 && frame < frameCount)
    .sort((a, b) => a - b);
}

export function stepReviewFrame(frames: readonly number[], frame: number, direction: -1 | 1) {
  let low = 0;
  let high = frames.length;
  while (low < high) {
    const middle = Math.floor((low + high) / 2);
    if (frames[middle] < frame || (direction === 1 && frames[middle] === frame)) low = middle + 1;
    else high = middle;
  }
  return frames[direction === 1 ? low : low - 1] ?? null;
}
