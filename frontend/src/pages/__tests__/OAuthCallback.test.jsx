import { render, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useNavigate } from 'react-router-dom';
import OAuthCallback from '../OAuthCallback';
import en from '../../../public/locales/en/translation.json';
import hi from '../../../public/locales/hi/translation.json';

vi.mock('react-router-dom', async () => ({
    ...(await vi.importActual('react-router-dom')),
    useNavigate: vi.fn(),
}));
vi.mock('../../utils/offlineStorage', () => ({ updateOfflineSession: vi.fn() }));
vi.mock('../../utils/pushSubscription', () => ({ removeBrowserPushSubscription: vi.fn() }));

describe('OAuthCallback', () => {
    const navigate = vi.fn();

    beforeEach(() => {
        vi.clearAllMocks();
        localStorage.clear();
        useNavigate.mockReturnValue(navigate);
    });

    const signIn = (params) => {
        window.history.replaceState({}, '', `/oauth-callback#${new URLSearchParams(params)}`);
        render(<OAuthCallback />);
    };

    it.each([
        ['teacher', '/dashboard'],
        ['student', '/student-dashboard'],
        ['parent', '/parent/dashboard'],
    ])('stores the session and sends a %s to %s', async (role, route) => {
        signIn({ token: 'access', refresh_token: 'refresh', role, email: 'a@example.com' });

        await waitFor(() => expect(navigate).toHaveBeenCalledExactlyOnceWith(route));
        expect(localStorage.getItem('token')).toBe('access');
        expect(JSON.parse(localStorage.getItem('user')).role).toBe(role);
        expect(window.location.hash).toBe('');
    });

    it.each([
        ['an unknown role', { token: 'access', role: 'visitor' }],
        ['no role', { token: 'access' }],
        ['no token', { role: 'parent' }],
    ])('returns to login without a session for %s', async (_case, params) => {
        signIn(params);

        await waitFor(() => expect(navigate).toHaveBeenCalledExactlyOnceWith('/login'));
        expect(localStorage.getItem('token')).toBeNull();
    });
});

describe('parent registration translations', () => {
    const keys = ['role_parent', 'role_parent_desc', 'parent_invitation'];

    it.each([['en', en], ['hi', hi]])('are present in %s', (_locale, { register }) => {
        for (const key of keys) expect(register[key]?.trim()).toBeTruthy();
    });

    it('are translated in Hindi', () => {
        for (const key of keys) expect(hi.register[key]).not.toBe(en.register[key]);
    });
});
