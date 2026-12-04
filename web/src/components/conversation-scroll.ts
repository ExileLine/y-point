export function isNearConversationEnd(container: HTMLElement) {
  return container.scrollHeight - container.scrollTop - container.clientHeight < 80;
}

export function scrollToConversationEnd(container: HTMLElement | null) {
  if (container) container.scrollTop = container.scrollHeight;
}
