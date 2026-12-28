
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import MarkAttendance from '../MarkAttendance';

// Mock the Axios API client
vi.mock('../../api/axiosClient', () => ({
    default: {
        get: vi.fn(),
        post: vi.fn(),
    },
}));

// Mock Axios used for the ML service health check
vi.mock('axios', () => ({
    default: {
        get: vi.fn().mockRejectedValue(new Error('ML service unavailable')),
    },
}));

// Mock teacher API
vi.mock('../../api/teacher', () => ({
    fetchMySubjects: vi.fn().mockResolvedValue([]),
    fetchSubjectStudents: vi.fn().mockResolvedValue([]),
}));

// Mock offline storage
vi.mock('../../utils/offlineStorage', () => ({
    saveOfflineAttendance: vi.fn(),
    getOfflineAttendanceCount: vi.fn().mockResolvedValue(0),
    updateOfflineSession: vi.fn(),
}));

// Mock toast notifications
vi.mock('react-hot-toast', () => {
    const toast = vi.fn();
    toast.success = vi.fn();
    toast.error = vi.fn();

    return { default: toast };
});

// Mock webcam and unrelated components
vi.mock('react-webcam', () => ({
    default: () => null,
}));

vi.mock('../../components/FaceOverlay', () => ({
    default: () => null,
}));

vi.mock('../../components/attendance/StartAttendanceModal', () => ({
    default: () => null,
}));

vi.mock('../../socket', () => ({
    default: {
        connected: false,
        on: vi.fn(),
        off: vi.fn(),
        connect: vi.fn(),
        emit: vi.fn(),
    },
}));

import api from '../../api/axiosClient';
import toast from 'react-hot-toast';
import socket from '../../socket';
import { fetchMySubjects } from '../../api/teacher';
import { saveOfflineAttendance } from '../../utils/offlineStorage';

describe('MarkAttendance Component', () => {
    beforeEach(() => {
        vi.clearAllMocks();

        api.post.mockResolvedValue({ data: { success: true } });

        Object.defineProperty(navigator, 'onLine', {
            configurable: true,
            value: true,
        });
    });

    const renderComponent = () => {
        return render(
            <MemoryRouter>
                <MarkAttendance />
            </MemoryRouter>
        );
    };

    it('renders the attendance confirmation button', async () => {
        renderComponent();

        expect(
            await screen.findByRole('button', {
                name: /mark_attendance\.confirm_button/i,
            })
        ).toBeInTheDocument();
    });

    it('sends the correct attendance confirmation API path', async () => {
        renderComponent();

        const confirmButton = await screen.findByRole('button', {
            name: /mark_attendance\.confirm_button/i,
        });

        fireEvent.click(confirmButton);

        await waitFor(() => {
            expect(api.post).toHaveBeenCalledWith(
                '/attendance/confirm',
                expect.objectContaining({
                    subject_id: null,
                    present_students: [],
                    absent_students: [],
                })
            );
        });

        expect(api.post).not.toHaveBeenCalledWith(
            '/api/attendance/confirm',
            expect.anything()
        );
    });

    it('saves offline attendance with the selected date', async () => {
        Object.defineProperty(navigator, 'onLine', { configurable: true, value: false });
        renderComponent();

        fireEvent.change(await screen.findByDisplayValue(/^\d{4}-\d{2}-\d{2}$/), {
            target: { value: '2026-01-05' },
        });
        fireEvent.click(
            screen.getByRole('button', { name: /mark_attendance\.confirm_button/i })
        );

        await waitFor(() => {
            expect(saveOfflineAttendance).toHaveBeenCalledWith(
                expect.objectContaining({ date: '2026-01-05' })
            );
        });
        expect(api.post).not.toHaveBeenCalled();
    });

    it('goes back to today when the date is cleared', async () => {
        renderComponent();
        const input = await screen.findByDisplayValue(/^\d{4}-\d{2}-\d{2}$/);
        const today = input.value;

        fireEvent.change(input, { target: { value: '2026-01-05' } });
        fireEvent.change(input, { target: { value: '' } });

        expect(input).toHaveValue(today);
    });

    it.each([true, false])('opens a subject when socket.connected is %s', async (connected) => {
        socket.connected = connected;
        localStorage.setItem('token', 'token');
        fetchMySubjects.mockResolvedValueOnce([{ _id: 'subject-1', name: 'Maths', code: 'M1' }]);
        renderComponent();

        fireEvent.change(await screen.findByRole('combobox'), {
            target: { value: 'subject-1' },
        });

        await waitFor(() =>
            expect(socket.on).toHaveBeenCalledWith('match_update', expect.any(Function))
        );
        expect(socket.connect).toHaveBeenCalledTimes(connected ? 0 : 1);
        socket.connected = false;
    });

    it('shows a success notification after successful submission', async () => {
        api.post.mockResolvedValueOnce({ data: { success: true } });

        renderComponent();

        const confirmButton = await screen.findByRole('button', {
            name: /mark_attendance\.confirm_button/i,
        });

        fireEvent.click(confirmButton);

        await waitFor(() => {
            expect(toast.success).toHaveBeenCalledWith(
                'mark_attendance.alerts.success'
            );
        });
    });

    it('shows an error notification when submission fails', async () => {
        api.post.mockRejectedValueOnce(new Error('API request failed'));

        renderComponent();

        const confirmButton = await screen.findByRole('button', {
            name: /mark_attendance\.confirm_button/i,
        });

        fireEvent.click(confirmButton);

        await waitFor(() => {
            expect(toast.error).toHaveBeenCalledWith(
                'mark_attendance.alerts.failed'
            );
        });
    });
});
