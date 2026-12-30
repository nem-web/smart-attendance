import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { BrowserRouter, useNavigate } from 'react-router-dom';
import Register from '../Register';

// Mock useNavigate
vi.mock('react-router-dom', async () => {
    const actual = await vi.importActual('react-router-dom');
    return {
        ...actual,
        useNavigate: vi.fn(),
    };
});

describe('Register Page', () => {
    const navigateMock = vi.fn();

    beforeEach(() => {
        vi.resetAllMocks();
        useNavigate.mockReturnValue(navigateMock);
        global.fetch = vi.fn();
    });
    afterEach(() => {
        vi.unstubAllEnvs();
        vi.restoreAllMocks();
    });
    it('renders registration form', () => {
        render(
            <BrowserRouter>
                <Register />
            </BrowserRouter>
        );
        expect(screen.getByRole('heading', { name: /register/i, level: 1 })).toBeInTheDocument();
        // The form fields appear only after role selection
    });

    it('shows form after role selection', () => {
        render(
            <BrowserRouter>
                <Register />
            </BrowserRouter>
        );

        // Select Student Role
        fireEvent.click(screen.getByText(/i am a student/i));

        // Check for student specific fields
        expect(screen.getByPlaceholderText(/john doe/i)).toBeInTheDocument();
        expect(screen.getByText(/roll number/i)).toBeInTheDocument();
    });

    it.each([
    ['http://localhost:8000', 'http://localhost:8000/api/auth/register'],
    ['http://localhost:8000/', 'http://localhost:8000/api/auth/register'],
    ['https://example.com', 'https://example.com/api/auth/register'],
    ['https://example.com/api', 'https://example.com/api/auth/register'],
    ['', '/api/auth/register'],
])('uses the correct registration endpoint for API URL "%s"', async (baseUrl, expectedUrl) => {
    vi.stubEnv('VITE_API_URL', baseUrl);

    const alertMock = vi.spyOn(window, 'alert').mockImplementation(() => {});

    global.fetch.mockResolvedValueOnce({
        ok: true,
        json: async () => ({}),
    });

    render(
        <BrowserRouter>
            <Register />
        </BrowserRouter>
    );

    fireEvent.click(screen.getByText(/i am a student/i));

    fireEvent.change(screen.getByPlaceholderText(/john doe/i), {
        target: { value: 'Test Student' },
    });

    fireEvent.change(screen.getByPlaceholderText('john@university.edu'), {
        target: { value: 'student@test.com' },
    });

    fireEvent.change(screen.getByPlaceholderText('register.create_password'), {
        target: { value: 'Password123!' },
    });

    fireEvent.click(screen.getByRole('button', { name: /^register$/i }));

    await waitFor(() => {
        expect(global.fetch).toHaveBeenCalledTimes(1);

        expect(global.fetch).toHaveBeenCalledWith(
            expectedUrl,
            expect.objectContaining({
                method: 'POST',
            })
        );

        expect(alertMock).toHaveBeenCalled();
        expect(navigateMock).toHaveBeenCalledWith('/login');
    });
});
it('handles registration failure without navigating', async () => {
    const alertMock = vi.spyOn(window, 'alert')
        .mockImplementation(() => {});

    global.fetch.mockResolvedValueOnce({
        ok: false,
        json: async () => ({
            detail: 'Email already registered',
        }),
    });

    render(
        <BrowserRouter>
            <Register />
        </BrowserRouter>
    );

    fireEvent.click(screen.getByText(/i am a student/i));

    fireEvent.change(screen.getByPlaceholderText(/john doe/i), {
        target: { value: 'Test Student' },
    });

    fireEvent.change(
        screen.getByPlaceholderText('john@university.edu'), {
            target: { value: 'student@test.com' },
        }
    );

    fireEvent.change(
        screen.getByPlaceholderText('register.create_password'), {
            target: { value: 'Password123!' },
        }
    );

    fireEvent.click(
        screen.getByRole('button', { name: /^register$/i })
    );

    await waitFor(() => {
        expect(
            screen.getByText('Email already registered')
        ).toBeInTheDocument();
    });

    expect(navigateMock).not.toHaveBeenCalled();
    expect(alertMock).not.toHaveBeenCalled();
});
});
