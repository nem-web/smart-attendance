import React from 'react';
import { describe, it, expect } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route, Link } from 'react-router-dom';
import axios from 'axios';
import i18next from 'i18next';
import { jsPDF } from 'jspdf';
import autoTable from 'jspdf-autotable';
import { io } from 'socket.io-client';

describe('Patched production dependency compatibility', () => {
  it('generates a valid PDF with jsPDF and jspdf-autotable', () => {
    const doc = new jsPDF();
    doc.text('Attendance Report', 14, 15);
    autoTable(doc, {
      head: [['Student', 'Status']],
      body: [
        ['Alice', 'Present'],
        ['Bob', 'Late'],
      ],
    });
    const output = doc.output('datauristring');
    expect(output).toContain('data:application/pdf');
    expect(output.length).toBeGreaterThan(200);
  });

  it('creates an Axios client with request interceptors', () => {
    const client = axios.create({ baseURL: '/api', withCredentials: true });
    const id = client.interceptors.request.use((config) => {
      config.headers['X-Test'] = 'ok';
      return config;
    });
    expect(typeof id).toBe('number');
    expect(client.defaults.baseURL).toBe('/api');
    expect(client.defaults.withCredentials).toBe(true);
  });

  it('supports route navigation with react-router-dom', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <nav>
          <Link to="/analytics">Go Analytics</Link>
        </nav>
        <Routes>
          <Route path="/" element={<div>Home View</div>} />
          <Route path="/analytics" element={<div>Analytics View</div>} />
        </Routes>
      </MemoryRouter>
    );

    expect(screen.getByText('Home View')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Go Analytics'));
    expect(screen.getByText('Analytics View')).toBeInTheDocument();
  });

  it('initializes socket.io-client without auto-connecting', () => {
    const socket = io('http://localhost:8000', {
      path: '/socket.io',
      transports: ['websocket'],
      autoConnect: false,
    });
    expect(socket.connected).toBe(false);
    expect(socket.io.opts.path).toBe('/socket.io');
    socket.close();
  });

  it('initializes i18next instance and resolves translations', async () => {
    const instance = i18next.createInstance();
    await instance.init({
      lng: 'en',
      fallbackLng: 'en',
      resources: {
        en: {
          translation: {
            greeting: 'Hello {{name}}',
          },
        },
      },
      interpolation: { escapeValue: false },
    });
    expect(instance.t('greeting', { name: 'Smart Attendance' })).toBe('Hello Smart Attendance');
  });
});
