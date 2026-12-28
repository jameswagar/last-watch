// One profile's outcome as browser_collector.mjs reports it: its posts, tagged with whose they are, and a status row.
// Every post read is passed on, however old: watchlist.py applies the window and uses the old ones to tell a quiet
// person from a broken read.
export function record({ person, platform, account }, { state, display, posts = [] }) {
  return {
    posts: posts.map(p => ({ ...p, platform, person })),
    status: { person, platform, account, state, display, posts: posts.length },
  };
}
