import { io } from "socket.io-client";

const BASE_URL =
  import.meta.env.VITE_API_URL || "https://smart-attendance-gsm7.onrender.com";

export const createSocket = () => io(BASE_URL, {
  path: "/socket.io",
  transports: ["websocket"],
  withCredentials: true,
  autoConnect: false,
  auth: (cb) => {
    const token =
      typeof localStorage !== "undefined" ? localStorage.getItem("token") : null;
    cb(token ? { token } : {});
  },
});

export default createSocket();
