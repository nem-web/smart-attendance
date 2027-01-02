const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repositoryRoot = path.join(__dirname, '..');

function readWorkflow(workflowPath) {
  return fs.readFileSync(path.join(repositoryRoot, workflowPath), 'utf8');
}

function readWorkflowScript(workflowPath) {
  const contents = readWorkflow(workflowPath);
  const marker = '          script: |\n';
  const start = contents.indexOf(marker);
  assert.notEqual(start, -1, `No github-script block found in ${workflowPath}`);

  const lines = contents.slice(start + marker.length).split('\n');
  const scriptLines = [];
  for (const line of lines) {
    if (line.trim() && !line.startsWith('            ')) break;
    scriptLines.push(line.startsWith('            ') ? line.slice(12) : '');
  }
  return scriptLines.join('\n');
}

test('issue claims workflow assigns a valid /assign request', async () => {
  const workflow = readWorkflow('.github/workflows/issue-claims.yml');
  assert.match(workflow, /issue_comment:\s*\n\s+types: \[created\]/);
  assert.match(workflow, /github\.event\.issue\.pull_request == null/);
  assert.match(workflow, /github\.event\.comment\.user\.type != 'Bot'/);

  const assignments = [];
  const comments = [];
  const github = {
    rest: {
      issues: {
        createComment: async (params) => comments.push(params.body),
        get: async () => ({ data: { state: 'open', assignees: [] } }),
        listForRepo: async () => ({ data: [] }),
        addAssignees: async (params) => assignments.push(...params.assignees),
      },
    },
    paginate: async (method, params) => (await method(params)).data,
    request: async () => ({ status: 204 }),
  };
  const context = {
    repo: { owner: 'example', repo: 'project' },
    issue: { number: 10 },
    payload: { comment: { body: '/assign', user: { login: 'contributor' } } },
  };

  await vm.runInNewContext(
    `(async () => { ${readWorkflowScript('.github/workflows/issue-claims.yml')} })()`,
    { github, context },
  );

  assert.deepEqual(assignments, ['contributor']);
  assert.deepEqual(comments, ['@contributor you have been automatically assigned. Thank you for your interest! 🚀']);

  context.payload.comment.body = 'I have a question about this issue.';
  await vm.runInNewContext(
    `(async () => { ${readWorkflowScript('.github/workflows/issue-claims.yml')} })()`,
    { github, context },
  );

  assert.deepEqual(assignments, ['contributor']);
  assert.deepEqual(comments, ['@contributor you have been automatically assigned. Thank you for your interest! 🚀']);
});

test('merged PR workflow is limited to merged close events and posts thanks', async () => {
  const workflow = readWorkflow('.github/workflows/pr-merged.yml');
  assert.match(workflow, /pull_request_target:\s*\n\s+types: \[closed\]/);
  assert.match(workflow, /if: github\.event\.pull_request\.merged == true/);

  const comments = [];
  const github = {
    graphql: async () => ({
      repository: {
        pullRequest: {
          closingIssuesReferences: {
            nodes: [{ number: 13, repository: { nameWithOwner: 'example/project' } }],
          },
        },
      },
    }),
    rest: {
      issues: {
        get: async () => { throw new Error('mock issue-close failure'); },
        createComment: async (params) => comments.push(params),
      },
    },
  };
  const context = {
    repo: { owner: 'example', repo: 'project' },
    issue: { number: 12 },
    payload: { pull_request: { user: { login: 'contributor' }, body: '' } },
  };

  await vm.runInNewContext(
    `(async () => { ${readWorkflowScript('.github/workflows/pr-merged.yml')} })()`,
    { github, context, core: { warning: () => {} } },
  );

  assert.equal(comments.length, 1);
  assert.equal(comments[0].issue_number, 12);
  assert.match(comments[0].body, /@contributor/);
  assert.match(comments[0].body, /Merged!/);
});

test('PR issue sync skips missing references and continues syncing valid issues', async () => {
  const warnings = [];
  const updatedBodies = [];
  const appliedLabels = [];
  const appliedAssignees = [];
  const requestedIssues = [];
  const github = {
    rest: {
      pulls: {
        get: async () => ({ data: { body: 'References #404 and Fixes #42' } }),
      },
      issues: {
        get: async ({ issue_number }) => {
          requestedIssues.push(issue_number);
          if (issue_number === 404) {
            throw Object.assign(new Error('Not Found'), { status: 404 });
          }
          if (issue_number === 42) {
            return {
              data: {
                number: 42,
                title: 'Valid issue',
                html_url: 'https://github.com/example/project/issues/42',
                state: 'open',
                body: 'Issue description',
                labels: [{ name: 'bug' }],
                assignees: [{ login: 'contributor' }],
              },
            };
          }
          return { data: { assignees: [] } };
        },
        update: async (params) => updatedBodies.push(params.body),
        addLabels: async (params) => appliedLabels.push(...params.labels),
        addAssignees: async (params) => {
          appliedAssignees.push(...params.assignees);
          return { data: { assignees: params.assignees.map(login => ({ login })) } };
        },
      },
    },
    graphql: async () => ({
      repository: {
        pullRequest: {
          closingIssuesReferences: {
            nodes: [{ number: 42, assignees: { nodes: [{ login: 'contributor' }] } }],
          },
        },
      },
    }),
  };
  const context = {
    repo: { owner: 'example', repo: 'project' },
    issue: { number: 10 },
    payload: {
      action: 'opened',
      pull_request: { user: { login: 'contributor', type: 'User' } },
    },
  };

  await vm.runInNewContext(
    `(async () => { ${readWorkflowScript('.github/workflows/pr-issue-sync.yml')} })()`,
    { github, context, core: { warning: (message) => warnings.push(message) } },
  );

  assert.deepEqual(requestedIssues, [10, 404, 42]);
  assert.deepEqual(warnings, ['Referenced issue #404 was not found; skipping it.']);
  assert.equal(updatedBodies.length, 1);
  assert.match(updatedBodies[0], /Valid issue/);
  assert.deepEqual(appliedLabels, ['bug']);
  assert.deepEqual(appliedAssignees, ['contributor']);
});

test('PR issue sync closes invalid PRs with a reason and exempts nem-web and Copilot', async () => {
  const runWith = async ({ author, closingIssues }) => {
    const comments = [];
    const closedPullRequests = [];
    const github = {
      graphql: async () => ({
        repository: {
          pullRequest: {
            closingIssuesReferences: { nodes: closingIssues },
          },
        },
      }),
      rest: {
        pulls: {
          get: async () => ({ data: { body: '' } }),
          update: async (params) => closedPullRequests.push(params),
        },
        issues: {
          createComment: async (params) => comments.push(params),
        },
      },
    };
    const context = {
      repo: { owner: 'example', repo: 'project' },
      issue: { number: 10 },
      payload: {
        action: 'synchronize',
        pull_request: { user: { login: author, type: 'User' } },
      },
    };

    const run = vm.runInNewContext(
      `(async () => { ${readWorkflowScript('.github/workflows/pr-issue-sync.yml')} })()`,
      { github, context, core: { info: () => {}, warning: () => {} } },
    );
    return { run, comments, closedPullRequests };
  };

  const mismatched = await runWith({
    author: 'contributor',
    closingIssues: [{ number: 42, assignees: { nodes: [{ login: 'other-user' }] } }],
  });
  await mismatched.run;
  assert.equal(mismatched.closedPullRequests[0].state, 'closed');
  assert.match(mismatched.comments[0].body, /@contributor is not assigned.*#42 \(@other-user\)/);

  const unlinked = await runWith({ author: 'contributor', closingIssues: [] });
  await unlinked.run;
  assert.equal(unlinked.closedPullRequests[0].state, 'closed');
  assert.match(unlinked.comments[0].body, /does not include a closing reference to an issue/);

  for (const author of ['nem-web', 'copilot-swe-agent[bot]']) {
    const exempt = await runWith({ author, closingIssues: [] });
    await exempt.run;
    assert.deepEqual(exempt.closedPullRequests, []);
    assert.deepEqual(exempt.comments, []);
  }

  const lookalike = await runWith({
    author: 'contributor-copilot',
    closingIssues: [],
  });
  await lookalike.run;
  assert.equal(lookalike.closedPullRequests[0].state, 'closed');
  assert.match(lookalike.comments[0].body, /does not include a closing reference to an issue/);

  const assigned = await runWith({
    author: 'contributor',
    closingIssues: [{ number: 42, assignees: { nodes: [{ login: 'CONTRIBUTOR' }] } }],
  });
  await assigned.run;
  assert.deepEqual(assigned.closedPullRequests, []);
  assert.deepEqual(assigned.comments, []);
});
