// Collapsed task-card reward cell.
//
// The public task store replaces an absent column with a display placeholder
// before the renderer sees it, so a card cannot decide "is there a reward?"
// from the text alone: a creator may legitimately type the placeholder words
// themselves. Presence therefore comes from the row (`rewardOmitted`), and the
// text is only trimmed for the empty case.

/** Placeholder the store substitutes for a column the row did not carry. */
export const REWARD_PLACEHOLDER = '[not provided or omitted]';

/** True when the task row carried a usable reward offer. */
export function rewardListed(task) {
  if (!task || task.rewardOmitted === true) return false;
  return typeof task.reward === 'string' && task.reward.trim() !== '';
}

/** Label for the collapsed card's meta line. */
export function rewardLabel(task) {
  return rewardListed(task) ? 'Reward listed' : 'No reward listed';
}
