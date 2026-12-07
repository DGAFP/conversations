import { Button } from '@gouvfr-lasuite/cunningham-react';
import {
  Suspense,
  useEffect as _useEffect,
  useState as _useState,
  lazy,
} from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import { css } from 'styled-components';

import NewChatIcon from '@/assets/icons/new-message-bold.svg?react';
import LogoAssistant from '@/assets/logo/logo-assistant.svg?react';
import { Box } from '@/components/';
import { productName } from '@/core';
import { useCunninghamTheme } from '@/cunningham';
import { useChatScroll } from '@/features/chat/hooks';
import { useChatPreferencesStore } from '@/features/chat/stores/useChatPreferencesStore';
import { BugFeedbackLink } from '@/features/feedback/Feedback';
import { useResponsiveStore } from '@/stores';
import { useConversationRouteId } from '@/utils';

import { HEADER_HEIGHT } from '../conf';

import { ButtonToggleLeftPanel } from './ButtonToggleLeftPanel';
import { LaGaufre } from './LaGaufre';

const UserInfo = lazy(() =>
  import('@/features/auth/components/UserInfo').then((mod) => ({
    default: mod.UserInfo,
  })),
);

const headerStyles = css`
  display: flex;
  position: absolute;
  top: 0;
  right: 0;
  z-index: 1000;
  width: 100%;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
`;

export const Header = () => {
  const { t } = useTranslation();
  const { spacingsTokens, componentTokens } = useCunninghamTheme();
  const showLaGaufre =
    (componentTokens as Record<string, unknown>)['la-gaufre'] === true;
  const { isDesktop } = useResponsiveStore();
  const { setPanelOpen } = useChatPreferencesStore();
  const { isAtTop } = useChatScroll();
  const navigate = useNavigate();
  const hasConversationIdInRoute = !!useConversationRouteId();

  return (
    <Box
      as="header"
      $css={headerStyles}
      style={{
        height: `${HEADER_HEIGHT}px`,
        padding: `${isDesktop ? '0' : '12px'} ${spacingsTokens['base']}`,
        background: `${
          isAtTop
            ? ''
            : 'linear-gradient(180deg, color-mix(in srgb, var(--c--contextuals--background--surface--primary) 75%, transparent) 0%, transparent 100%)'
        }`,
        backdropFilter: `${isAtTop ? 'blur(0px)' : 'blur(0.8px)'}`,
      }}
    >
      {!isDesktop && (
        <Box className="selector-header">
          <ButtonToggleLeftPanel />
        </Box>
      )}
      <Box
        $align="center"
        className="container"
        $gap={spacingsTokens['xs']}
        $direction="row"
        $position="relative"
        $height="fit-content"
        $flex={isDesktop ? undefined : '1'}
        $justify={isDesktop ? undefined : 'center'}
      >
        {isDesktop && (
          <Box className="selector-header">
            <ButtonToggleLeftPanel />
          </Box>
        )}
        {!isDesktop && !hasConversationIdInRoute && (
          <LogoAssistant
            aria-label={t('{{productName}} Logo', { productName })}
            height="32px"
            width="auto"
          />
        )}
      </Box>
      {!isDesktop ? (
        <Box $direction="row" $gap={spacingsTokens['sm']} $align="center">
          <Box className="selector-header">
            <Button
              size="small"
              onClick={() => {
                void navigate('/');
                setPanelOpen(false);
              }}
              className="mobile-no-focus"
              aria-label={t('New chat')}
              color="brand"
              variant="tertiary"
              icon={<NewChatIcon height="24px" />}
            />
          </Box>
        </Box>
      ) : (
        <Box $align="center" $direction="column">
          <Box
            $direction="row"
            $align="center"
            $gap="4px"
            className="selector-header"
          >
            <BugFeedbackLink />
            {showLaGaufre && <LaGaufre />}
            <Suspense fallback={null}>
              <UserInfo />
            </Suspense>
          </Box>
        </Box>
      )}
    </Box>
  );
};
