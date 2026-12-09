export interface UgoiraClockState {
  frame: number
  carryMs: number
}

const MAX_CLOCK_STEP_MS = 250

export function advanceUgoiraClock(
  state: UgoiraClockState,
  deltaMs: number,
  delays: readonly number[],
): UgoiraClockState {
  if (!delays.length) return { frame: 0, carryMs: 0 }
  const count = delays.length
  let frame = Math.max(0, Math.min(count - 1, state.frame))
  let carry = Math.max(0, state.carryMs) + Math.max(0, Math.min(MAX_CLOCK_STEP_MS, deltaMs))

  for (let steps = 0; steps < count + 4; steps++) {
    const duration = Math.max(16, delays[frame] || 80)
    if (carry < duration) break
    carry -= duration
    frame = (frame + 1) % count
  }
  return { frame, carryMs: carry }
}

export interface UgoiraScrubSession {
  readonly playing: boolean
  setPlaying: (next: boolean) => void
  togglePlay: () => boolean
  beginScrub: () => void
  endScrub: () => boolean
}

export function createUgoiraScrubSession(initialPlaying = true): UgoiraScrubSession {
  let playing = initialPlaying
  let resumeAfterScrub: boolean | null = null

  return {
    get playing() {
      return playing
    },
    setPlaying(next: boolean) {
      playing = next
      resumeAfterScrub = null
    },
    togglePlay() {
      playing = !playing
      resumeAfterScrub = null
      return playing
    },
    beginScrub() {
      if (resumeAfterScrub === null) {
        resumeAfterScrub = playing
      }
      playing = false
    },
    endScrub() {
      if (resumeAfterScrub !== null) {
        playing = resumeAfterScrub
        resumeAfterScrub = null
      }
      return playing
    },
  }
}
