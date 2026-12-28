// frontend/src/utils/offlineStorage.js
import { openDB } from 'idb';

const DB_NAME = 'attendance-db';
const STORE_NAME = 'offline-confirmations';

// The signed-in account, for the service worker, which cannot read localStorage.
// It has its own database because a new version of attendance-db could not open
// while an older tab still uses it.
const SESSION_DB_NAME = 'attendance-session';
const SESSION_STORE_NAME = 'session';
const SESSION_KEY = 'current';

export const initDB = async () => {
  return openDB(DB_NAME, 1, {
    upgrade(db) {
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: 'id', autoIncrement: true });
      }
    },
  });
};

const openSessionDB = () =>
  openDB(SESSION_DB_NAME, 1, {
    upgrade(db) {
      db.createObjectStore(SESSION_STORE_NAME);
    },
  });

// The user ID in an access token, or null
const getTokenOwner = (token) => {
  try {
    const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    return JSON.parse(atob(payload)).user_id ?? null;
  } catch {
    return null;
  }
};

// Items saved by older versions have no owner, but they have the owner's token
export const getAttendanceOwner = (item) => item.owner ?? getTokenOwner(item.token);

export const saveOfflineAttendance = async (data) => {
  const owner = getTokenOwner(localStorage.getItem("token"));
  if (!owner) throw new Error("Sign in to save attendance offline");
  const db = await initDB();
  return db.add(STORE_NAME, {
    ...data,
    owner,
    timestamp: Date.now(),
  });
};

// Counts only what the signed-in account saved
export const getOfflineAttendanceCount = async () => {
  const owner = getTokenOwner(localStorage.getItem("token"));
  const items = await getAllOfflineAttendance();
  return items.filter((item) => owner && getAttendanceOwner(item) === owner).length;
};

export const getOfflineSession = async () => {
  const db = await openSessionDB();
  return db.get(SESSION_STORE_NAME, SESSION_KEY);
};

/**
 * Tell the service worker which account is signed in. Call this after every
 * change of the token in localStorage: login, refresh and logout.
 * Attendance is sent only for this account; other accounts' items stay queued.
 */
export const updateOfflineSession = async () => {
  try {
    const db = await openSessionDB();
    const token = localStorage.getItem("token"); // read last, so the newest change wins
    const owner = getTokenOwner(token);
    if (!owner) {
      await db.delete(SESSION_STORE_NAME, SESSION_KEY);
      return;
    }
    await db.put(SESSION_STORE_NAME, { owner, token }, SESSION_KEY);
    if (await getOfflineAttendanceCount()) {
      navigator.serviceWorker?.controller?.postMessage({ type: 'SYNC_NOW' });
    }
  } catch (error) {
    console.error("Could not update the offline session", error);
  }
};

export const getAllOfflineAttendance = async () => {
  const db = await initDB();
  return db.getAll(STORE_NAME);
};

export const deleteOfflineAttendance = async (id) => {
  const db = await initDB();
  return db.delete(STORE_NAME, id);
};
