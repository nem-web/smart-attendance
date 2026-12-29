import React, { useEffect, useState } from "react";
import { 
  Search,  
  Download, 
  Plus, 
  ArrowUpRight,
  ArrowDownRight
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { toast } from "react-hot-toast";
import { fetchMySubjects, fetchSubjectStudents, fetchStudentsTrends, exportStudentRoster } from "../api/teacher";

export const STUDENTS_PAGE_SIZE = 25;

export default function StudentList() {
  const { t } = useTranslation();
  const [subjects, setSubjects] = useState([]);
  const [subjectsLoading, setSubjectsLoading] = useState(true);
  const [selectedSubject, setSelectedSubject] = useState(null);
  const [subjectData, setSubjectData] = useState({
    subjectId: null,
    students: [],
    trends: {},
  });
  const [searchTerm, setSearchTerm] = useState("");
  const [selectedFilter, setSelectedFilter] = useState("All");
  const [sortOrder, setSortOrder] = useState("desc");
  const [currentPage, setCurrentPage] = useState(1);
  const [isExporting, setIsExporting] = useState(false);
  const navigate = useNavigate();

  useEffect(() => {
    fetchMySubjects()
      .then(setSubjects)
      .catch((error) => {
        console.error("Failed to fetch subjects:", error);
      })
      .finally(() => setSubjectsLoading(false));
  }, []);

  useEffect(() => {
    if (!selectedSubject) return;
    let cancelled = false;

    // Fetch students and trends in parallel
    Promise.all([
      fetchSubjectStudents(selectedSubject),
      fetchStudentsTrends(selectedSubject),
    ])
      .then(([studentsData, trendsData]) => {
        if (cancelled) return;
        setSubjectData({
          subjectId: selectedSubject,
          students: Array.isArray(studentsData) ? studentsData : [],
          trends: trendsData && typeof trendsData === "object" ? trendsData : {},
        });
      })
      .catch((error) => {
        if (cancelled) return;
        console.error("Failed to fetch student data:", error);
        toast.error("Failed to load student data");
        setSubjectData({
          subjectId: selectedSubject,
          students: [],
          trends: {},
        });
      });

    return () => {
      cancelled = true;
    };
  }, [selectedSubject]);

  const hasMatchingData =
    Boolean(selectedSubject) && subjectData.subjectId === selectedSubject;
  const students = hasMatchingData ? subjectData.students : [];
  const trends = hasMatchingData ? subjectData.trends : {};
  const studentsLoading = Boolean(selectedSubject) && !hasMatchingData;

  const verifiedStudents = students.filter(
    (s) => s.verified === true
  );

  // Helper function to calculate attendance percentage
  const calculateAttendancePercentage = (student) => {
    const present = student.attendance?.present ?? 0;
    const absent = student.attendance?.absent ?? 0;
    const total = present + absent;
    return total > 0 ? Math.round((present / total) * 100) : 0;
  };

  // Filter students based on search term and attendance filter
  const normalizedSearch = searchTerm.toLowerCase();
  const filteredStudents = verifiedStudents.filter((student) => {
    // Search filter
    const matchesSearch =
      (student.name ?? "").toLowerCase().includes(normalizedSearch) ||
      (student.roll ?? "").toLowerCase().includes(normalizedSearch);
    
    if (!matchesSearch) return false;

    // Attendance filter
    if (selectedFilter === "All") return true;
    
    const percentage = calculateAttendancePercentage(student);
    
    switch (selectedFilter) {
      case "High (> 90%)":
        return percentage > 90;
      case "Medium (75-90%)":
        return percentage >= 75 && percentage <= 90;
      case "Low (< 75%)":
        return percentage < 75;
      default:
        return true;
    }
  });

  // Sort students by attendance percentage
  const sortedStudents = [...filteredStudents].sort((a, b) => {
    const percentageA = calculateAttendancePercentage(a);
    const percentageB = calculateAttendancePercentage(b);
    
    return sortOrder === "desc" ? percentageB - percentageA : percentageA - percentageB;
  });

  const totalStudents = sortedStudents.length;
  const totalPages = Math.max(1, Math.ceil(totalStudents / STUDENTS_PAGE_SIZE));
  const safePage = Math.min(Math.max(currentPage, 1), totalPages);
  const startIndex = (safePage - 1) * STUDENTS_PAGE_SIZE;
  const endIndex = startIndex + STUDENTS_PAGE_SIZE;
  const paginatedStudents = sortedStudents.slice(startIndex, endIndex);
  const showingFrom = totalStudents === 0 ? 0 : startIndex + 1;
  const showingTo = Math.min(endIndex, totalStudents);

  const handlePageChange = (nextPage) => {
    setCurrentPage(Math.min(Math.max(nextPage, 1), totalPages));
  };

  const handleSubjectChange = (e) => {
    setSelectedSubject(e.target.value || null);
    setCurrentPage(1);
  };

  const handleSearchChange = (e) => {
    setSearchTerm(e.target.value);
    setCurrentPage(1);
  };

  const handleFilterChange = (filter) => {
    setSelectedFilter(filter);
    setCurrentPage(1);
  };

  const handleSortToggle = () => {
    setSortOrder(prev => prev === "desc" ? "asc" : "desc");
    setCurrentPage(1);
  };

  const handleExportRoster = async () => {
    setIsExporting(true);
    try {
      const blob = await exportStudentRoster(selectedSubject);
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `student_roster_${new Date().toISOString().split('T')[0]}.pdf`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.URL.revokeObjectURL(url);
      toast.success("Roster exported successfully");
    } catch {
      toast.error("Failed to export roster");
    } finally {
      setIsExporting(false);
    }
  };


  // Helper to get color classes
  const getColorClasses = (color) => {
    switch (color) {
      case "green": return "bg-[var(--success)] text-[var(--text-on-primary)]";
      case "amber": return "bg-[var(--warning)] text-[var(--text-on-primary)]";
      case "red": return "bg-[var(--danger)] text-[var(--text-on-primary)]";
      default: return "bg-[var(--text-body)] text-[var(--text-on-primary)]";
    }
  };

  const getBarColor = (color) => {
    switch (color) {
      case "green": return "bg-[var(--success)]";
      case "amber": return "bg-[var(--warning)]";
      case "red": return "bg-[var(--danger)]";
      default: return "bg-[var(--text-body)]";
    }
  };

  // Derive Top Performers and Needs Support
  const studentsWithAttendance = verifiedStudents.map(student => ({
    ...student,
    attendancePercentage: calculateAttendancePercentage(student)
  }));
  
  const topPerformers = [...studentsWithAttendance]
    .sort((a, b) => b.attendancePercentage - a.attendancePercentage)
    .slice(0, 3);

  const needsSupport = [...studentsWithAttendance]
    .sort((a, b) => a.attendancePercentage - b.attendancePercentage)
    .slice(0, 3);

  return (
    <div className="min-h-screen bg-[var(--bg-primary)] p-6 md:p-8">
      <div className="max-w-7xl mx-auto space-y-6">
      
      {/* --- HEADER --- */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h2 className="text-2xl font-bold text-[var(--text-main)]">{t('students.title')}</h2>
          <p className="text-[var(--text-body)]">{t('students.subtitle')}</p>
        </div>
        <div className="flex items-center gap-3">
          <button 
            onClick={handleExportRoster}
            disabled={isExporting}
            className="px-4 py-2 bg-[var(--bg-card)] border border-[var(--border-color)] text-[var(--text-main)] rounded-lg hover:bg-[var(--bg-secondary)] font-medium flex items-center gap-2 transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed">
            <Download size={18} />
            {isExporting ? t('common.loading', 'Loading...') : t('students.export_list')}
          </button>
          <button
           onClick={() => navigate('/add-students')}
           className="px-4 py-2 bg-[var(--primary)] text-[var(--text-on-primary)] rounded-lg hover:bg-[var(--primary-hover)] font-medium flex items-center gap-2 shadow-sm transition cursor-pointer">
            <Plus size={18} />
            {t('students.add_student')}
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-4 gap-6">
        
        {/* --- MAIN LIST (Left Side - 3 cols) --- */}
        <div className="xl:col-span-3 space-y-4">
          
          {/* Filters Bar */}
          <div className="bg-[var(--bg-card)] p-4 rounded-xl border border-[color:var(--border-color)] shadow-sm">
            
            {/* Search */}
            <div className="relative w-full mb-3">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 text-[color:var(--text-body)]" size={18} />
              <input 
                type="text" 
                placeholder={t('students.search_placeholder')}
                value={searchTerm}
                onChange={handleSearchChange}
                className="w-full h-10 pl-10 pr-4 bg-[color:var(--bg-secondary)] border-none rounded-lg text-sm focus:ring-2 focus:ring-[color:var(--primary)] outline-none"
              />
            </div>

            {/* Filter Controls */}
            <div className="flex flex-wrap items-center gap-2">
              {/* <select
                value={selectedSubject || ""}
                onChange={(e) => setSelectedSubject(e.target.value)}
                className="flex items-center gap-1 text-sm font-medium text-[color:var(--text-body)] px-3 py-1.5 hover:bg-[color:var(--bg-secondary)] rounded-lg cursor-pointer"
              >
                <option value="">{t('students.select_subject')}</option>
                {subjects.map(s => (
                  <option key={s._id} value={s._id}>
                    {s.name} ({s.code})
                  </option>
                ))}
              </select> */}
            <div className="w-[220px] min-w-[220px] shrink-0">
              <select value={selectedSubject || ""}
                onChange={handleSubjectChange}
                disabled={subjectsLoading}
                className="w-full h-9 text-sm font-medium text-[color:var(--text-body)] px-3 bg-[color:var(--bg-secondary)] rounded-lg cursor-pointer disabled:cursor-not-allowed disabled:opacity-60 outline-none focus:ring-2 focus:ring-[color:var(--primary)]"
                title={t("students.select_subject")}
              >
                {subjectsLoading ? (<option value="">{t("common.loading", "Loading...")}</option>
              ) : ( 
                <>
                 <option value="">{t("students.select_subject")}</option> 
                 {subjects.map((s) => (
                   <option key={s._id} value={s._id}>
                   {s.name} ({s.code})
                 </option>
                ))}
                </>
               )}
             </select>
            </div>

              {/* <button 
                onClick={handleSortToggle}
                className="flex items-center gap-1 text-sm font-medium text-[color:var(--text-body)] px-3 py-1.5 hover:bg-[color:var(--bg-secondary)] rounded-lg cursor-pointer"
                title="Sort by attendance"
              >
                <span className="hidden sm:inline">{t('students.sort_by_attendance')}</span>
                <span className="sm:hidden">{t('common.sort', 'Sort')}</span>
                <ChevronDown 
                  size={14} 
                  className={`transition-transform ${sortOrder === "asc" ? "rotate-180" : ""}`} 
                />
              </button> */}
              <button
                onClick={handleSortToggle}
                className="h-9 px-3 rounded-lg text-sm font-medium text-[color:var(--text-body)] hover:bg-[color:var(--bg-secondary)] flex items-center gap-2 cursor-pointer"
                title={t("students.sort_by_attendance")}
                type="button"
              >
                {sortOrder === "asc" ? <ArrowUpRight size={16} /> : <ArrowDownRight size={16} />}
                <span className="hidden md:inline">{t("students.sort_by_attendance")}</span>
              </button>
              
              <div className="hidden md:block h-6 w-px bg-[color:var(--border-color)] mx-1"></div>

              {["All", "High (> 90%)", "Medium (75-90%)", "Low (< 75%)"].map((filter) => {
                const getLabel = () => {
                   if (filter === "All") return t('students.filters.all');
                   if (filter.includes("High")) return t('students.filters.high');
                   if (filter.includes("Medium")) return t('students.filters.medium');
                   if (filter.includes("Low")) return t('students.filters.low');
                   return filter;
                };

                const getShortLabel = () => {
                   const label = getLabel();
                   // Heuristic: take first word if manageable or specific logic
                   if (label.includes("High")) return "High"; // Fallback specific logic 
                   if (label.includes("Medium")) return "Med";
                   return label.split(' ')[0];
                };

                return (
                  <button 
                    type="button"
                    key={filter}
                    onClick={() => handleFilterChange(filter)}
                    className={`h-9 px-3 rounded-lg text-sm font-medium transition cursor-pointer ${
                      selectedFilter === filter 
                      ? "bg-[var(--primary)]/10 text-[var(--primary)]"
                      : "text-[var(--text-body)] hover:bg-[var(--bg-secondary)]"
                    }`}
                    title={getLabel()}
                  >
                    <span className="hidden md:inline">{getLabel()}</span>
                    <span className="md:hidden">{getShortLabel()}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Student Table */}
          <div className="bg-[var(--bg-card)] rounded-xl border border-[var(--border-color)] shadow-sm overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full min-w-[800px]">
                <thead className="bg-[var(--bg-secondary)] border-b border-[var(--border-color)]">
                  <tr className="text-left text-xs font-semibold text-[var(--text-body)] opacity-80 uppercase tracking-wider">
                    <th className="px-6 py-4">{t('students.table.roll_number')}</th>
                    <th className="px-6 py-4">{t('students.table.student')}</th>
                    <th className="px-6 py-4">{t('students.table.visual_grade')}</th>
                    <th className="px-6 py-4">{t('students.table.trend')}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-color)]">
                  {studentsLoading ? (
                    <tr>
                      <td colSpan="4" className="px-6 py-12 text-center text-sm text-[var(--text-body)] opacity-80">
                        {t('common.loading', 'Loading...')}
                      </td>
                    </tr>
                  ) : paginatedStudents.length === 0 ? (
                    <tr>
                      <td colSpan="4" className="px-6 py-12 text-center">
                        <div className="text-[var(--text-body)] opacity-80">
                          <p className="text-lg font-medium">{t('students.no_students_found')}</p>
                          <p className="text-sm mt-1">
                            {searchTerm && selectedFilter !== "All" 
                              ? t('students.no_match_filter', { query: searchTerm, filter: selectedFilter })
                              : searchTerm
                              ? t('students.no_match', { query: searchTerm })
                              : t('students.no_match_selected_filter', { filter: selectedFilter })}
                          </p>
                        </div>
                      </td>
                    </tr>
                  ) : (
                    paginatedStudents.map((student) => {
                      const percentage = calculateAttendancePercentage(student);
                      const studentTrend = trends[student.student_id] || { trend: 0 };
                      const trend = studentTrend.trend;

                    // derive UI-only values (NO design change)
                    let color = "amber";
                    let status = t('students.status.moderate');

                    if (percentage > 90) {
                      color = "green";
                      status = t('students.status.excellent');
                    } else if (percentage < 75) {
                      color = "red";
                      status = t('students.status.at_risk');
                    }

                    return (
                      <tr
                        key={student.student_id}
                        className="hover:bg-[var(--bg-secondary)] transition-colors group"
                      >
                        {/* Roll Number column */}
                        <td className="px-6 py-4">
                          <p>{student.roll}</p>
                        </td>

                        {/* Name Column */}
                        <td className="px-6 py-4">
                          <div className="flex items-center gap-3">
                            <div className="w-10 h-10 rounded-full bg-[var(--bg-secondary)] flex items-center justify-center text-[var(--text-body)] opacity-80 font-bold text-sm">
                              <img src={student.avatar} alt="students-avatar" className="rounded-full w-10 h-10" />
                            </div>
                            <div>
                              <div className="font-semibold text-[var(--text-main)]">
                                {student.name}
                              </div>
                            </div>
                          </div>
                        </td>

                        {/* Visual Grade Column */}
                        <td className="px-6 py-4">
                          <div className="flex items-center gap-3 w-48">
                            {/* The Pill */}
                            <div
                              className={`px-3 py-1 rounded-full text-xs font-bold whitespace-nowrap shadow-sm ${getColorClasses(
                                color
                              )}`}
                            >
                              {percentage}% {status}
                            </div>

                            {/* The Bar */}
                            <div className="h-2 flex-1 bg-[var(--bg-secondary)] rounded-full overflow-hidden">
                              <div
                                className={`h-full rounded-full ${getBarColor(color)}`}
                                style={{ width: `${percentage}%` }}
                              />
                            </div>
                          </div>
                        </td>

                        {/* Trend Column */}
                        <td className="px-6 py-4">
                          {trend > 0 ? (
                            <div className="flex items-center gap-1 text-xs font-semibold text-[var(--success)]">
                              <ArrowUpRight size={14} />
                              <span>+{Math.abs(trend)}%</span>
                            </div>
                          ) : trend < 0 ? (
                            <div className="flex items-center gap-1 text-xs font-semibold text-[var(--danger)]">
                              <ArrowDownRight size={14} />
                              <span>-{Math.abs(trend)}%</span>
                            </div>
                          ) : (
                            <div className="flex items-center gap-1 text-xs font-medium text-[var(--text-body)]/70">
                              <span>—</span>
                              <span>{t('students.trend.stable')}</span>
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })
                  )}
                </tbody>

              </table>
            </div>
            
            {/* Pagination Footer */}
            <div className="px-6 py-4 border-t border-[var(--border-color)] flex flex-wrap items-center justify-between gap-3 text-xs text-[var(--text-body)] opacity-80">
              <span>
                {totalStudents === 0
                  ? t('students.pagination.showing', { current: 0, total: 0 })
                  : t('students.pagination.showing_range', {
                      from: showingFrom,
                      to: showingTo,
                      total: totalStudents,
                    })}
              </span>
              <nav
                aria-label={t('students.pagination.label', 'Student list pages')}
                className="flex items-center gap-2"
              >
                <button
                  type="button"
                  onClick={() => handlePageChange(safePage - 1)}
                  disabled={studentsLoading || safePage <= 1}
                  className="px-3 py-1 border border-[var(--border-color)] rounded hover:bg-[var(--bg-secondary)] cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-transparent"
                >
                  {t('students.pagination.previous')}
                </button>
                <span className="tabular-nums">
                  {t('students.pagination.page_info', {
                    current: safePage,
                    total: totalPages,
                  })}
                </span>
                <button
                  type="button"
                  onClick={() => handlePageChange(safePage + 1)}
                  disabled={studentsLoading || safePage >= totalPages}
                  className="px-3 py-1 border border-[var(--border-color)] rounded hover:bg-[var(--bg-secondary)] cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-transparent"
                >
                  {t('students.pagination.next')}
                </button>
              </nav>
            </div>
          </div>
        </div>

        {/* --- RIGHT SIDEBAR (Stats) (1 col) --- */}
        <div className="xl:col-span-1 space-y-6">
          
          {/* Card 1: Attendance Bands */}
          <div className="bg-[var(--bg-card)] p-5 rounded-xl border border-[var(--border-color)] shadow-sm">
            <h3 className="font-semibold text-[var(--text-main)] mb-1">{t('students.stats.attendance_bands')}</h3>
            <p className="text-xs text-[var(--text-body)] mb-4">{t('students.stats.bands_desc')}</p>
            
            <div className="space-y-3">
              <div className="flex justify-between items-center text-sm">
                <span className="text-[var(--text-body)]">{t('students.stats.high_attendance')}</span>
                <span className="px-2 py-0.5 bg-[var(--success)]/10 text-[var(--success)] rounded text-xs font-bold">{"> 90%"}</span>
              </div>
              <div className="flex justify-between items-center text-sm">
                <span className="text-[var(--text-body)]">{t('students.stats.medium_attendance')}</span>
                <span className="px-2 py-0.5 bg-[var(--warning)]/10 text-[var(--warning)] rounded text-xs font-bold">75-90%</span>
              </div>
              <div className="flex justify-between items-center text-sm">
                <span className="text-[var(--text-body)]">{t('students.stats.low_attendance')}</span>
                <span className="px-2 py-0.5 bg-[var(--danger)]/10 text-[var(--danger)] rounded text-xs font-bold">{"< 75%"}</span>
              </div>
            </div>
          </div>

          {/* Card 2: Top Performers */}
          {topPerformers.length > 0 && (
            <div className="bg-[var(--bg-card)] p-5 rounded-xl border border-[var(--border-color)] shadow-sm">
              <h3 className="font-semibold text-[var(--text-main)] mb-1">{t('students.stats.top_performers')}</h3>
              <p className="text-xs text-[var(--text-body)] mb-4">{t('students.stats.top_performers_desc')}</p>
              
              <div className="space-y-4">
                {topPerformers.map((s, i) => (
                  <div key={s.student_id ?? s._id} className="flex items-center justify-between">
                    <div className="flex items-center gap-3">
                      <div className="w-6 h-6 rounded-full bg-[var(--primary)]/10 text-[var(--primary)] flex items-center justify-center text-xs font-bold">{i+1}</div>
                      <span className="text-sm font-medium text-[var(--text-body)]">{s.name}</span>
                    </div>
                    <span className="text-sm font-bold text-[var(--text-main)]">{s.attendancePercentage}%</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Card 3: Needs Support */}
          {needsSupport.length > 0 && (
            <div className="bg-[var(--bg-card)] p-5 rounded-xl border border-[var(--border-color)] shadow-sm">
              <h3 className="font-semibold text-[var(--text-main)] mb-1">{t('students.stats.needs_support')}</h3>
              <p className="text-xs text-[var(--text-body)] mb-4">{t('students.stats.needs_support_desc')}</p>
              
              <div className="space-y-4">
                {needsSupport.map((s, i) => (
                  <div key={s.student_id ?? s._id} className="flex items-center justify-between">
                    <div className="flex items-center gap-3">
                      <div className="w-6 h-6 rounded-full bg-[var(--danger)]/10 text-[var(--danger)] flex items-center justify-center text-xs font-bold">{i+1}</div>
                      <span className="text-sm font-medium text-[var(--text-body)]">{s.name}</span>
                    </div>
                    <span className="text-sm font-bold text-[var(--text-main)]">{s.attendancePercentage}%</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

      </div>
      </div>
    </div>
  );
}