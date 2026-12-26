import type { Register } from 'claude-code'

// Change YOUR_NAME to your Windows user folder before loading this add-on.
const FILE = 'C:/Users/YOUR_NAME/InboxWatch/data/claude-limits.json'

// Percentages and reset times only; nothing from the conversation is saved.
export const register: Register = on => {
  on('session.measure', async ($, e, next) => {
    if (e.rateLimits.length > 0) {
      const limits = e.rateLimits.map(({ kind, percentUsed, resetsAt }) => ({ kind, percentUsed, resetsAt }))
      try {
        await $.fs.write(FILE, JSON.stringify({ at: new Date().toISOString(), limits }))
      } catch {
        // The recap keeps the previous reading.
      }
    }
    return next(e)
  })
}
