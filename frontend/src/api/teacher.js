import api from "./axiosClient"
import { toLocalDate } from "../utils/localDate"

/** The date range of a report, for the preview and every export. */
export const reportDates = (startDate, endDate) => ({
  ...(startDate && { start_date: toLocalDate(startDate) }),
  ...(endDate && { end_date: toLocalDate(endDate) }),
});

export const fetchReportPreview = async (subjectId, startDate, endDate) => {
  const res = await api.get("/reports/preview", {
    params: { subject_id: subjectId, ...reportDates(startDate, endDate) },
  });
  return res.data;
};

export const fetchMySubjects = async () => {
  const res = await api.get("/settings/teachers/me/subjects");
  return res.data;
};

export const fetchSubjectStudents = async (subjectId, params) => {
  const config =
    params && Object.keys(params).length > 0 ? { params } : undefined;
  const res = await api.get(
    `/settings/teachers/subjects/${subjectId}/students`,
    config
  );
  return res.data;
};

export const fetchStudentsTrends = async (subjectId) => {
  const res = await api.get(`/settings/teachers/subjects/${subjectId}/students/trends`);
  return res.data;
};

export const verifyStudent = (subjectId, studentId) =>
  api.post(`/settings/teachers/subjects/${subjectId}/students/${studentId}/verify`);

export const deleteStudent = (subjectId, studentId) =>
  api.delete(`/settings/teachers/subjects/${subjectId}/students/${studentId}`);

export const exportAttendanceCSV = async (subjectId, startDate, endDate) => {
  const res = await api.get("/reports/export/csv", {
    params: {
      subject_id: subjectId,
      ...reportDates(startDate, endDate)
    },
    responseType: 'blob'
  });
  return res.data;
};

export const exportCombinedReport = async (startDate, endDate) => {
  const res = await api.get("/reports/export/combined-pdf", {
    params: reportDates(startDate, endDate),
    responseType: 'blob'
  });
  return res.data;
};

export const exportStudentRoster = async (subjectId = null) => {
  const params = new URLSearchParams();
  if (subjectId) {
    params.append("subject_id", subjectId);
  }
  
  const res = await api.get(`/students/export/roster/pdf?${params}`, {
    responseType: 'blob'
  });
  return res.data;
};
