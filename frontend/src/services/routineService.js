import { apiRequest } from './api';

export const routineService = {
    listRoutines: (includeInactive = false) =>
        apiRequest(`/api/routines?include_inactive=${includeInactive ? 'true' : 'false'}`),

    getTodaySteps: () => apiRequest('/api/routines/today'),

    createRoutine: (payload) =>
        apiRequest('/api/routines', {
            method: 'POST',
            body: JSON.stringify(payload),
        }),

    updateRoutine: (routineId, payload) =>
        apiRequest(`/api/routines/${routineId}`, {
            method: 'PATCH',
            body: JSON.stringify(payload),
        }),

    deleteRoutine: (routineId) =>
        apiRequest(`/api/routines/${routineId}`, {
            method: 'DELETE',
        }),

    addStep: (routineId, payload) =>
        apiRequest(`/api/routines/${routineId}/steps`, {
            method: 'POST',
            body: JSON.stringify(payload),
        }),

    updateStep: (stepId, payload) =>
        apiRequest(`/api/routines/steps/${stepId}`, {
            method: 'PATCH',
            body: JSON.stringify(payload),
        }),

    deleteStep: (stepId) =>
        apiRequest(`/api/routines/steps/${stepId}`, {
            method: 'DELETE',
        }),

    toggleStep: (stepId, completed) =>
        apiRequest(`/api/routines/steps/${stepId}/toggle`, {
            method: 'POST',
            body: JSON.stringify(completed === undefined ? {} : { completed: Boolean(completed) }),
        }),
};
