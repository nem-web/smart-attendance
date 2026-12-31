import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import toast from 'react-hot-toast';
import api from '../../api/axiosClient';
import MarkAttendance from '../MarkAttendance';

const { socket, handlers, server, modal, camera } = vi.hoisted(() => {
    const handlers = {};
    // Answers of the server, by event name.
    const server = {};
    const emit = vi.fn();
    return {
        handlers,
        server,
        modal: { props: null },
        camera: { props: null },
        socket: {
            connected: true,
            on: (event, handler) => { handlers[event] = handler; },
            off: (event) => { delete handlers[event]; },
            connect: () => {},
            emit,
            timeout: () => ({
                emit: (event, data, callback) => {
                    emit(event, data);
                    if (server[event] instanceof Promise) server[event].then((ack) => callback(null, ack));
                    else if (event in server) callback(null, server[event]);
                    else callback(new Error('timeout'));
                },
            }),
        },
    };
});

vi.mock('../../socket', () => ({ default: socket }));
vi.mock('../../api/axiosClient', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('../../hooks/useMlReadiness', () => ({
    useMlReadiness: () => ({ status: 'ready', isReady: true, retry: vi.fn() }),
}));
vi.mock('../../api/teacher', () => ({
    fetchMySubjects: vi.fn().mockResolvedValue([
        { _id: 'maths', name: 'Maths', code: 'M1' },
        { _id: 'physics', name: 'Physics', code: 'P1' },
    ]),
    fetchSubjectStudents: vi.fn().mockResolvedValue([
        { student_id: 'alice', name: 'Alice', roll: '1' },
        { student_id: 'bob', name: 'Bob', roll: '2' },
    ]),
}));
vi.mock('../../utils/offlineStorage', () => ({
    saveOfflineAttendance: vi.fn(),
    getOfflineAttendanceCount: vi.fn().mockResolvedValue(0),
    updateOfflineSession: vi.fn(),
}));
vi.mock('react-hot-toast', () => ({
    default: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));
vi.mock('react-webcam', () => ({
    default: (props) => { camera.props = props; return null; },
}));
vi.mock('../../components/FaceOverlay', () => ({ default: () => null }));
vi.mock('../../components/attendance/StartAttendanceModal', () => ({
    default: (props) => { modal.props = props; return <div>QR view</div>; },
}));

const START = 'mark_attendance.qr_fallback.start';
const emitted = (event) => socket.emit.mock.calls.filter(([name]) => name === event);
const receive = (event, data) => act(() => handlers[event](data));
const reason = (name) => `mark_attendance.qr_fallback.reasons.${name}`;

describe('QR fallback on the face attendance page', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        modal.props = null;
        localStorage.setItem('token', 'token');
        api.post.mockResolvedValue({ data: {} });
        for (const event of Object.keys(server)) delete server[event];
        Object.assign(server, {
            join_session: { ok: true, generation: 'g1' },
            set_qr_fallback: { ok: true },
            open_qr_fallback: { ok: true, reason: 'ml_timeout' },
        });
    });

    const openClass = async () => {
        const view = render(<MemoryRouter><MarkAttendance /></MemoryRouter>);
        await screen.findByText(/Maths/);
        fireEvent.change(screen.getByRole('combobox'), { target: { value: 'maths' } });
        await waitFor(() => expect(handlers.ml_error).toBeDefined());
        return view;
    };
    const allowFallback = async () => {
        fireEvent.click(screen.getByRole('checkbox'));
        await waitFor(() => expect(screen.getByRole('checkbox')).toBeChecked());
    };

    it('is off by default, but has the server watch the face session', async () => {
        await openClass();
        expect(screen.getByRole('checkbox')).not.toBeChecked();
        receive('ml_error', { message: 'down', reason: 'ml_unavailable' });
        expect(screen.getByRole('alert')).toHaveTextContent(reason('ml_unavailable'));
        expect(screen.queryByText(START)).not.toBeInTheDocument();
        expect(emitted('join_session')).toHaveLength(1);
        expect(emitted('set_qr_fallback')).toHaveLength(0);
    });

    it('opens the QR view for the same face session after a technical failure', async () => {
        await openClass();
        await allowFallback();
        expect(screen.queryByText(START)).not.toBeInTheDocument();

        const alice = { status: 'present', student: { id: 'alice' } };
        for (let i = 0; i < 3; i++) receive('match_update', { match: alice });
        receive('ml_error', { message: 'slow', reason: 'ml_timeout' });
        fireEvent.click(screen.getByText(START));
        await screen.findByText('QR view');

        const { sessionId } = emitted('join_session')[0][1];
        expect(emitted('join_session')[0][1]).toEqual({ sessionId, subjectId: 'maths', mode: 'face' });
        expect(emitted('open_qr_fallback')[0][1]).toEqual({
            sessionId, generation: 'g1', reason: 'ml_timeout',
        });
        expect(modal.props).toMatchObject({
            sessionId, subjectId: 'maths', mode: 'face',
            fallbackLabel: reason('ml_timeout'), facePresentIds: ['alice'],
        });
        // Frames stop while the QR view runs the class.
        expect(handlers.match_update).toBeUndefined();
    });

    it('shows why the server refused and stays on the face page', async () => {
        server.open_qr_fallback = { ok: false, message: 'Face recognition is working.' };
        await openClass();
        await allowFallback();
        receive('ml_error', { message: 'slow', reason: 'ml_timeout' });
        fireEvent.click(screen.getByText(START));
        await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Face recognition is working.'));
        expect(screen.queryByText('QR view')).not.toBeInTheDocument();
    });

    it('leaves the option off when the server does not answer', async () => {
        delete server.set_qr_fallback;
        await openClass();
        fireEvent.click(screen.getByRole('checkbox'));
        await waitFor(() =>
            expect(toast.error).toHaveBeenCalledWith('mark_attendance.qr_fallback.no_answer'));
        expect(screen.getByRole('checkbox')).not.toBeChecked();
    });

    it.each(['spoof', 'unknown'])('does not offer fallback for a %s face', async (status) => {
        await openClass();
        await allowFallback();
        receive('match_update', { match: { status, student: null } });
        receive('complete', { status: 'complete' });
        expect(screen.getByText(`mark_attendance.qr_fallback.${status}`)).toBeInTheDocument();
        expect(screen.queryByText(START)).not.toBeInTheDocument();
    });

    it('withdraws the offer once a frame is processed again', async () => {
        await openClass();
        await allowFallback();
        receive('ml_error', { message: 'x', reason: 'ml_error' });
        receive('complete', { status: 'failed' });
        expect(screen.getByText(START)).toBeInTheDocument();
        receive('complete', { status: 'complete' });
        expect(screen.queryByText(START)).not.toBeInTheDocument();
    });

    it('does not treat other errors as technical face failures', async () => {
        await openClass();
        await allowFallback();
        receive('ml_error', { message: 'Forbidden' });
        expect(screen.queryByText(START)).not.toBeInTheDocument();
    });

    it('detects a missing camera and a lost connection', async () => {
        await openClass();
        act(() => camera.props.onUserMediaError(new Error('NotFound')));
        expect(screen.getByRole('alert')).toHaveTextContent(reason('camera_unavailable'));
        act(() => camera.props.onUserMedia());
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        receive('disconnect');
        expect(screen.getByRole('alert')).toHaveTextContent(reason('network_interruption'));
    });

    it('keeps QR check-ins when the face roster is confirmed afterwards', async () => {
        await openClass();
        await allowFallback();
        receive('ml_error', { message: 'slow', reason: 'ml_timeout' });
        fireEvent.click(screen.getByText(START));
        await screen.findByText('QR view');
        act(() => modal.props.onClose());
        fireEvent.click(screen.getByText('mark_attendance.confirm_button'));
        await waitFor(() => expect(api.post).toHaveBeenCalledWith(
            '/attendance/confirm', expect.objectContaining({ preserve_existing_present: true })));
    });

    it.each([
        ['class', () => fireEvent.change(screen.getByRole('combobox'), { target: { value: 'physics' } })],
        ['date', () => fireEvent.change(screen.getByDisplayValue(/^\d{4}-/), { target: { value: '2026-01-05' } })],
    ])('ignores a late answer after the teacher changes the %s', async (_what, change) => {
        await openClass();
        await allowFallback();
        receive('ml_error', { message: 'slow', reason: 'ml_timeout' });
        let answer;
        server.open_qr_fallback = new Promise((resolve) => { answer = resolve; });
        fireEvent.click(screen.getByText(START));
        await waitFor(() => expect(emitted('open_qr_fallback')).toHaveLength(1));
        change();
        await act(async () => answer({ ok: true, reason: 'ml_timeout' }));
        expect(screen.queryByText('QR view')).not.toBeInTheDocument();
        expect(toast.error).not.toHaveBeenCalled();
    });

    it('closes a session that opened after the teacher left it', async () => {
        await openClass();
        const { sessionId } = emitted('join_session')[0][1];
        let answer;
        server.join_session = new Promise((resolve) => { answer = resolve; });
        fireEvent.click(screen.getByRole('checkbox'));
        fireEvent.change(screen.getByRole('combobox'), { target: { value: 'physics' } });
        expect(screen.getByRole('checkbox')).toBeEnabled();
        await act(async () => answer({ ok: true, generation: 'late' }));
        expect(emitted('end_session')).toContainEqual(['end_session', { sessionId, generation: 'late' }]);
        expect(emitted('set_qr_fallback')).toHaveLength(0);
        expect(screen.getByRole('checkbox')).not.toBeChecked();
    });

    it('ends its server session when the teacher changes class', async () => {
        await openClass();
        await allowFallback();
        const { sessionId } = emitted('join_session')[0][1];
        fireEvent.change(screen.getByRole('combobox'), { target: { value: 'physics' } });
        await waitFor(() => expect(emitted('end_session')).toEqual([
            ['end_session', { sessionId, generation: 'g1' }],
        ]));
        expect(screen.getByRole('checkbox')).not.toBeChecked();
    });
});
