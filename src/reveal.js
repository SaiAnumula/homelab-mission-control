/**
 * Move keyboard focus to a host's card or tab, bring it into view, and mark it
 * briefly so a mouse user, who gets no focus ring, sees where they landed.
 *
 * @param {HTMLElement} element
 * @param {ScrollLogicalPosition} block
 */
export function revealElement(element, block) {
  const reduce = globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  element.focus({ preventScroll: true })
  element.scrollIntoView({ block, inline: 'nearest', behavior: reduce ? 'auto' : 'smooth' })
  element.classList.remove('mc-revealed')
  // Reading layout restarts the animation when the same host is revealed twice in a row.
  void element.offsetWidth
  element.classList.add('mc-revealed')
  // With reduced motion the mark is static, so it stays until focus moves on.
  const clear = () => element.classList.remove('mc-revealed')
  element.addEventListener('animationend', clear, { once: true })
  element.addEventListener('blur', clear, { once: true })
}
