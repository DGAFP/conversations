import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { AppWrapper } from '@/tests/utils';

import { Feedback } from '../Feedback';

describe('Feedback', () => {
  it('renders the updated Tchap link in the feedback modal', async () => {
    const user = userEvent.setup();
    render(<Feedback />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('button', { name: 'Give feedback' }));

    const tchapLink = screen.getByRole('link', { name: /Write on Tchap/i });
    expect(tchapLink).toHaveAttribute(
      'href',
      'https://tchap.gouv.fr/#/room/#support-utilisateurs-assistant-rh---beta-sgcd:agent.dinum.tchap.gouv.fr',
    );
    expect(tchapLink).toHaveAttribute('target', '_blank');
    expect(tchapLink).toHaveAttribute('rel', 'noopener noreferrer');
  });
});
