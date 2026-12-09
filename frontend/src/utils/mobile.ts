/** 设备判定：手机端走精简壳（对话框优先），PC 保持完整布局。 */

export const MOBILE_MAX_WIDTH = 820

export function isMobileDevice(): boolean {
  if (typeof window === 'undefined') return false
  const ua = navigator.userAgent || ''
  const uaMobile = /Android|iPhone|iPad|iPod|Windows Phone|HarmonyOS|Mobile/i.test(ua)
  const narrow = window.matchMedia(`(max-width: ${MOBILE_MAX_WIDTH}px)`).matches
  return narrow || uaMobile
}

/** 登录后/根路径的默认落点：手机直接进对话框，PC 进知识库列表。 */
export function homePathForDevice(): string {
  return isMobileDevice() ? '/platform/creatChat' : '/platform/knowledge-bases'
}
