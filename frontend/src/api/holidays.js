import api from "./axiosClient";

/**
 * Fetch all holidays for the authenticated teacher.
 * @returns {Promise<{holidays: Array}>}
 */
export const getHolidays = async () => {
  const res = await api.get("/schedule/holidays");
  return res.data;
};

/**
 * Add a new holiday.
 * @param {{ date: string, name: string }} data
 * @returns {Promise<{id: string, date: string, name: string}>}
 */
export const addHoliday = async (data) => {
  const res = await api.post("/schedule/holidays", data);
  return res.data;
};

/**
 * Delete a holiday by ID.
 * @param {string} id - The holiday's MongoDB _id
 * @returns {Promise<{message: string}>}
 */
export const deleteHoliday = async (id) => {
  const res = await api.delete(`/schedule/holidays/${id}`);
  return res.data;
};

/**
 * Fetch saved opt-in holiday calendar configuration.
 */
export const getHolidayCalendarConfig = async () => {
  const res = await api.get("/schedule/holidays/calendar-config");
  return res.data;
};

/**
 * Save opt-in holiday calendar configuration (region, academic year, timezone).
 */
export const saveHolidayCalendarConfig = async (data) => {
  const res = await api.put("/schedule/holidays/calendar-config", data);
  return res.data;
};

/**
 * Preview candidate public holidays without persisting them.
 */
export const previewHolidayCalendar = async (data) => {
  const res = await api.post("/schedule/holidays/calendar-preview", data);
  return res.data;
};

/**
 * Persist teacher-approved candidate holidays with provenance.
 */
export const importHolidayCalendar = async (data) => {
  const res = await api.post("/schedule/holidays/calendar-import", data);
  return res.data;
};