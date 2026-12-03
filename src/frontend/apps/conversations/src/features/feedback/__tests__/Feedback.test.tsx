import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { AppWrapper } from '@/tests/utils';

import { Feedback } from '../Feedback';

describe('Feedback', () => {
  it('renders the updated form and Tchap links in the feedback modal', async () => {
    const user = userEvent.setup();
    render(<Feedback />, { wrapper: AppWrapper });

    await user.click(screen.getByRole('button', { name: 'Give feedback' }));

    const formLink = screen.getByRole('link', {
      name: /Give a quick opinion/i,
    });
    expect(formLink).toHaveAttribute(
      'href',
      'https://grist.numerique.gouv.fr/o/assistantrhinterne/forms/wvd1YdBDrLaSrMfwn3wiqU/26',
    );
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
