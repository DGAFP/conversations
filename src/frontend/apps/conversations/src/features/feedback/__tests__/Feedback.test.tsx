import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { AppWrapper } from '@/tests/utils';

import { BugFeedbackLink, FEEDBACK_FORM_URL, Feedback } from '../Feedback';

const mockConfig = vi.fn();
vi.mock('@/core/config', () => ({
  useConfig: () => ({
    data: mockConfig() as Record<string, unknown> | undefined,
  }),
}));

beforeEach(() => {
  mockConfig.mockReturnValue({ ASSISTANT_RH_ENABLED: false });
});

describe('Feedback', () => {
  it('renders the updated form and Tchap links in the feedback modal', async () => {
    const user = userEvent.setup();
    render(<Feedback />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('button', { name: 'Give feedback' }));

    const formLink = screen.getByRole('link', {
      name: /Give a quick opinion/i,
    });
    expect(formLink).toHaveAttribute('href', FEEDBACK_FORM_URL);
    expect(formLink).toHaveAttribute('target', '_blank');
    expect(formLink).toHaveAttribute('rel', 'noopener noreferrer');

    const tchapLink = screen.getByRole('link', { name: /Write on Tchap/i });
    expect(tchapLink).toHaveAttribute(
      'href',
      'https://tchap.gouv.fr/#/room/#support-utilisateurs-assistant-rh---beta-sgcd:agent.dinum.tchap.gouv.fr',
    );
    expect(tchapLink).toHaveAttribute('target', '_blank');
    expect(tchapLink).toHaveAttribute('rel', 'noopener noreferrer');
  });
});

describe('BugFeedbackLink', () => {
  it('renders nothing when Assistant RH is disabled', () => {
    render(<BugFeedbackLink />, { wrapper: AppWrapper });
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('renders a direct link to the bug feedback form when Assistant RH is enabled', () => {
    mockConfig.mockReturnValue({ ASSISTANT_RH_ENABLED: true });
    render(<BugFeedbackLink />, { wrapper: AppWrapper });

    const link = screen.getByRole('link', { name: /Report a bug/i });
    expect(link).toHaveAttribute('href', FEEDBACK_FORM_URL);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });
});
