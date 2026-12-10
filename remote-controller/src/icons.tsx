// 리모컨 아이콘 (단색 SVG, 색은 currentColor 를 따름)

export function MicIcon() {
  return (
    <svg width="28" height="40" viewBox="0 0 28 40" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" aria-hidden="true">
      <rect x="7.5" y="2" width="13" height="23" rx="6.5" />
      <path d="M2 19a12 12 0 0 0 24 0" />
      <path d="M14 31v7" />
    </svg>
  )
}

const TRIANGLE = {
  up: 'M12 4 22 20H2z',
  down: 'M12 20 2 4h20z',
  left: 'M4 12 20 2v20z',
  right: 'M20 12 4 22V2z',
}

export function Triangle({ dir, size = 26 }: { dir: keyof typeof TRIANGLE; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
      <path d={TRIANGLE[dir]} fill="currentColor" strokeLinejoin="round" stroke="currentColor" strokeWidth="2" />
    </svg>
  )
}

export function PlusIcon() {
  return (
    <svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true">
      <path d="M16 3v26M3 16h26" stroke="currentColor" strokeWidth="5" strokeLinecap="round" />
    </svg>
  )
}

export function MinusIcon() {
  return (
    <svg width="34" height="32" viewBox="0 0 34 32" aria-hidden="true">
      <path d="M3 16h28" stroke="currentColor" strokeWidth="5" strokeLinecap="round" />
    </svg>
  )
}
