type InstallRequest = Event & {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
};

// Capture the single-use prompt before auth resolves or the drawer mounts.
// Keep it in memory only and never trigger it without a user gesture.
let pending: InstallRequest | undefined;
let installed = false;

export function hasInstalledShell() {
  return installed || 'dsaDesktop' in window || window.matchMedia?.('(display-mode: standalone)').matches
    || (navigator as Navigator & { standalone?: boolean }).standalone === true;
}

export function setupPwa() {
  if ('dsaDesktop' in window || !window.isSecureContext) return;
  window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault();
    pending = event as InstallRequest;
  });
  window.addEventListener('appinstalled', () => {
    pending = undefined;
    installed = true;
  });
  if (import.meta.env.PROD && 'serviceWorker' in navigator) {
    // Failure here must not prevent a normal web session.
    void navigator.serviceWorker.register('/aistock-sw.js', { updateViaCache: 'none' }).catch(() => {});
  }
}

export async function requestInstall() {
  const request = pending;
  pending = undefined;
  if (!request) return false;
  try {
    await request.prompt();
    return (await request.userChoice).outcome === 'accepted';
  } catch {
    return false;
  }
}
