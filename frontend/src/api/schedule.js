import api from "./axiosClient";

export const getSettings = async () => {
  const res = await api.get("/settings");
  return res.data;
};

export const updateSettings = async (payload) => {
  const res = await api.put("/settings", payload);
  return res.data;
};

export const getTodaySchedule = async () => {
  const res = await api.get("/schedule/today");
  return res.data;
};

export const previewCalendarImport = async (file) => {
  const formData = new FormData();
  formData.append("file", file);
  const res = await api.post("/schedule/import/preview", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return res.data;
};

export const confirmCalendarImport = async (payload) => {
  const res = await api.post("/schedule/import/confirm", payload);
  return res.data;
};
